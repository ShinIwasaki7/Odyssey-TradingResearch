"""トレードの図: 実験の版ごとに、勝ち 1 場面・負け 1 場面のローソク足の図を 1 枚の HTML に書く。

設計の正本は D30 §5（トレードの図示）・§6（閲覧の守り）・§9 の T1〜T10。人間の指示
（2026-12-01）: ローソク足を土台にし、移動平均線を合図に使う戦略は移動平均線も重ね、合図と
Entry・Exit を矢印で示す。金額は出さない。

- **使う run**（D30 §5.2）: 標準の組の、最後の fold で選ばれた試行の、選定区間の run 1 つ。
  ほかの fold・試行で代えない。選ばれた試行が無ければ「選ばれた試行が無い」の 1 文だけの
  図のファイルを書く。run のフォルダが無ければ（消された後）何も書かずに終える
  （すでにある図を上書きしない）。
- **場面**（D30 §5.3）: 勝ちの取引のうち損益（`trade_profit`）が中央値に最も近い 1 件と、
  同じ選び方の負けの 1 件。引き分けは除く。偶数の件数の中央値は中央の 2 つの平均、
  同じ近さなら取引の番号の小さい方。
- **図**（D30 §5.4）: 時間足は役割「入る合図」の部品の時間足。窓は合図の 40 本前から
  Exit の 10 本後。run の区間（選定区間）の外の足を描かず、300 本を超えれば合図・Entry・
  Exit の周りを残して間を中略する。価格の単位の出力（移動平均線・高値安値）を線で重ね、
  違う時間足の線は階段にする。損切りと利確の水準を段の線で重ねる。
- **閲覧の守り**（D30 §6）: run の区間が 2024-01-01 にかかれば何も書かずに終了コード 2。
  snapshot は研究履歴の partition だけを、読み取りの許可の値を渡さずに読み、足の終わりが
  2024-01-01 を越える足を捨てる。標準出力には置き場と場面の件数だけを出す（成績の数値・
  例外の文を出さない）。図は人間と ADR-0041 の 4 つの役だけが開く。
- **出力**: `<runs-root>/runs/experiments/<実験>/v<版>/charts/index.html`（git 管理外）。
  CSS と SVG は埋め込み、外部へ通信しない。作成時刻を入れず、同じ入力からは同じ
  バイト列になる。
- **縮小の図**（D30-11 (a)、D30 の仮置き 41。D30 実装 PR 9）: 図のページと同じフォルダに、
  場面ごとの図（SVG）を同じ絵のまま `win.svg`・`loss.svg` にも書く（研究の画面が画像として載せる。
  色と線の太さはファイルの中に持つ）。図を描いていない場面（取引が無い・Entry か Exit の足が
  無い）のファイルは書かず、前に書いた同じ名前のファイルを消す（古い場面が残らないように）。
  ページを書きかけの名前（`.tmp` で終わる名前。run の直後の段 `tools.ops.run_experiment` が
  渡す）で書くときは、縮小の図も書きかけの名前（`win.svg.tmp`・`loss.svg.tmp`）で書き、
  置き換えは段の側が行う。何も書かない結末（run のフォルダが無い・終了コード 1・2）では
  縮小の図にも触れない。

使い方（順 11 の終了までは人間が手で呼ぶ。D30 §5.5）::

    python -m tools.viewer.trade_charts --runs-root <置き場> --experiment <実験> --version <版>

カードの置き場は `--repo-root`（既定は `--runs-root` と同じ）の下の `research/hypotheses/`。

終了コード: 0 = 書いた（または「選ばれた試行が無い」の 1 文を書いた、または run のフォルダが
無いので書かなかった）、1 = 材料が読めない・足りない（何も書かない）、2 = run の区間が
2024 年にかかる（何も書かない）。

実装の仮置き（PR 本文の一覧と同じ番号。一覧の全件は PR 本文）:

1. 取引表（評価の `TRADES`）だけは polars で必要な列を直接読む。`fs_store` に取引表の読み口が
   無く、本 PR は `src/` を変えないため（設計の仮置き 19 からの外れ。判断履歴の表は
   `fs_store` の読み口で読む）。
2. 足は、snapshot に受入れのときに 1 分足から作って保存された合図の時間足の系列をそのまま
   読む（run が見た足と同じ）。その系列が snapshot に無ければ終了コード 1。
3. 足と時刻の対応: 合図 = 合図の時刻までに確定した最後の足、Entry・Exit = 約定の時刻を含む
   足。線の値は「足の終わりまでに出た最後の出力」、損切り・利確は「足の終わりより前に
   適用された最後の水準」。
4. 中略の区切りは両端の足を含めて数える（3 つの区切りで最大 133 本。設計の「最大 130 本」は
   概数として読んだ）。

規則の文と場面の説明（D30 v0.4 §5.4 の 4〜6。人間の 2026-12-01 の感想 §0.4）:

- **規則の文**: 記録票の実験設定の全文の先頭の生成の印（`generated-by: research_runner
  card=<カード> card_sha256=<SHA-256> …`。D25 §3.8）からカードを引き、`research/hypotheses/` の
  `queue/`・`taken/`・`done/` で同じ名前・同じ SHA-256 のファイルを読む。欄には、そのカードの
  読み戻し（`tools.cards.readback`）の章 1 と同じ「Entry の条件」「Exit の条件」の機械の文を
  そのまま出す（D30 実装 PR 5 で、カードの `rule` の写しと仮の注記から差し替えた。試験 R7）。
  印が無い（カードより前の実験・手で書いた実験設定）・ファイルが無い・中身が違う・カードの書式に
  合わないときは、推測の文を書かずに「規則の文が無い」と理由を出す。
- **場面の説明**: 合図 → Entry → Exit の時刻と価格と決済の理由を 3 行にまとめる。決済の理由は
  対応の表（`CLOSE_CAUSE_TEXTS`）で平易な日本語にし、表に無い値は値のまま出す（推測の訳を
  付けない）。

条件の指標と足の名前（D30 v0.5 §5.4 の 8・9。人間の 2026-12-01 18:44 の感想）:

- **条件の指標**: 戦略の部品の一覧とカタログの契約の出力の型から機械的に決める（カードごとの
  決め打ちは無い）。価格の単位の指標（移動平均線・高値安値など）は価格の図に重ね、価格と
  目盛りの違う指標（値幅の平均など）は価格の図の下の小さな図に出す（仮置き 33）。値は戦略の
  本体が run の中で出した値そのもの（部品の出力の表）で、図の道具は計算し直さない。図より
  長い時間足の指標（1時間足の図の日足の EMA など）は、その足が確定した時点から次の確定まで
  同じ値の階段の線にする。図に出せない指標は「図に出していない条件の指標」に名前を出す。
- **足の名前**: 算用数字で書く（「15分足」）。規則の欄の機械の文も算用数字で出る（読み戻しの
  足の名前の訳。カードの `rule` の漢数字を直す処理（仮置き 34）は、`rule` を写さなくなったので
  D30 実装 PR 5 で外した）。

研究の画面へ戻るリンク（D30 実装 PR 2）: ページの上と下に、研究の画面（既定の置き場
`<runs-root>/runs/viewer/index.html`）のその版の「結果」へ戻るリンクを置く。研究の画面に
埋め込まれて開いたときも画面全体を移す（`target="_top"`）。別窓で開いた（タブの履歴が 1 つ）
ときはタブを閉じて元の研究の画面に戻し、閉じられないとき・同じタブで開いたときは研究の画面へ
移る（D30 の仮置き 37。読み戻しのページと同じ小さなスクリプト 1 つで、外部へ通信しない）。

ページの順（D30 §13.3・仮置き 40。D30 実装 PR 9）: 戻る → 見出し → この戦略の規則 →
（取引が無い旨）→ 勝ちの場面 → 負けの場面 → 閉じた「この図について」（組・fold・試行・run の
前置きと、図に出していない条件の指標）→ 戻る。図に出していない指標があるときは、規則の欄の
下に 1 行の案内を出す。場面の中の順と中身は変えない。

見た目（D30 v0.6 §5.4 の 10。人間の 3 回目の感想）: ローソク足を最も濃く不透明に塗り、指標の
線は薄い色・細い線・低めの不透明度にして色相と線の種類で見分ける。重ね順は 指標の線 →
ローソク足 → 損切り・利確 → 矢印と印。明るい配色と暗い配色で同じ考え方にする。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import Path
from typing import Any, Final, Protocol
from urllib.parse import quote

import polars as pl
import yaml

from odyssey_fx.backtest.trace.recorder import TraceTable
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.money import decimal_from_str, kernel_context
from odyssey_fx.common.time import UtcTime
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    evaluation_directory,
    experiment_directory,
    read_selections,
    read_unit_records,
    run_directory,
)
from odyssey_fx.evaluation.application.manifest import EvaluationTable, RunEvaluationId
from odyssey_fx.evaluation.application.ports import ColumnValueKind, TraceColumnSpec
from odyssey_fx.evaluation.domain.search import TrialPhase, TrialRunRecord, TrialUnitKey
from odyssey_fx.evaluation.domain.variant import Variant
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.domain.access import AccessClass
from odyssey_fx.strategy.catalog.initial import INITIAL_CATALOG
from odyssey_fx.strategy.catalog.registry import ContractKey
from odyssey_fx.strategy.declarations.datatypes import (
    ACCOUNT_CONTEXT_V1,
    CONDITION_STATE_V1,
    CONFIRMATION_RESULT_V1,
    MANAGEMENT_ACTION_V1,
    MARKET_PERMISSION_V1,
    OPPORTUNITY_V1,
    ORDER_INTENT_V1,
    POSITION_CONTEXT_V1,
    PRICE_OFFSET_V1,
    PRICE_V1,
    PROTECTION_LEVELS_V1,
    RATIO_V1,
    VOLUME_V1,
)
from odyssey_fx.strategy.declarations.specs import PortKind
from tools.cards.readback import card_conditions
from tools.cards.sentences import ConditionTexts, Line
from tools.ops.hypothesis_cards.card import (
    CARD_ID_PATTERN,
    CardFormatError,
    experiment_id_of,
    parse_card,
)
from tools.ops.hypothesis_cards.repo import CARD_PLACES, HYPOTHESES_DIR

EXIT_OK = 0
EXIT_INPUT = 1
EXIT_SEALED = 2

#: 2024-01-01 以降のデータは開かない（ADR-0037 第1項、D30 の仮置き 14）。
SEALED_FROM = datetime(2024, 1, 1, tzinfo=UTC)
#: 窓の本数（D30 の仮置き 6・32）。
BEFORE_SIGNAL = 40
AFTER_EXIT = 10
MAX_BARS = 300
#: 中略のときに残す本数（D30 の仮置き 32）。
AFTER_ENTRY_KEEP = 20
AROUND_EXIT_KEEP = 20
AFTER_SIGNAL_KEEP = 20
AROUND_ENTRY_KEEP = 20

JST = timezone(timedelta(hours=9))

#: 標準の組（D30 の仮置き 5）。
VARIANT = Variant.STANDARD

#: 足の名前は算用数字で書く（人間の 2026-12-01 18:44 の感想「十五分足の十五が漢字」。D30 v0.5）。
_TIMEFRAME_NAMES: Mapping[str, str] = {
    "1m": "1分足",
    "15m": "15分足",
    "1h": "1時間足",
    "4h_ny17": "4時間足",
    "1d_ny17": "日足",
}

#: 取引表の決済の理由（`close_cause`。D06 §7.3・§7.5 の `CloseCause`）→ 平易な日本語。
#: 表に無い値は値のまま出し、推測の訳を付けない（D30 §5.4 の 5）。
CLOSE_CAUSE_TEXTS: Mapping[str, str] = {
    "STOP_LOSS": "損切りに到達",
    "TAKE_PROFIT": "利確に到達",
    "STRATEGY_EXIT": "戦略の出口の部品が決済を指示",
    "EMERGENCY": "約定の直後の緊急決済（約定のずれが許容を超えた）",
}
NO_CLOSE_CAUSE = "決済の理由の記録なし"

#: 実験設定の先頭の生成の印（D25 §3.8。`generate.header_line` に `# ` を付けた形）。
_GENERATED_BY = re.compile(
    r"^# generated-by: research_runner card=(?P<card>\S+) "
    r"card_sha256=(?P<sha>[0-9a-f]{64}) generator=\S+$"
)

_SIDE_NAMES: Mapping[str, str] = {"BUY": "買い", "SELL": "売り"}

_OUTCOME_NAMES: Mapping[str, str] = {"WIN": "勝ち", "LOSS": "負け"}

#: 場面の種類 → 図のページの節の `id` と縮小の図のファイルの名前の頭（研究の画面の
#: `CHART_SCENES` と同じ。`charts/win.svg`・`charts/loss.svg`。D30 の仮置き 41）。
SCENE_FILES: Mapping[str, str] = {"WIN": "win", "LOSS": "loss"}
#: 書きかけの名前の印（run の直後の段 `tools.ops.run_experiment` の `index.html.tmp` と同じ）。
PARTIAL_SUFFIX = ".tmp"


class ChartInputError(Exception):
    """図の材料が読めない・足りない（何も書かずに終了コード 1）。"""


# --- 足 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChartBar:
    """図に描く 1 本の足（区間は半開 `[start, end)`。UTC）。"""

    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


class BarSource(Protocol):
    """系列の足を、区間 `[start, end)` に収まるものだけ時刻の順に返す。"""

    def bars(
        self, snapshot_id: str, series: str, start: datetime, end: datetime
    ) -> Sequence[ChartBar]: ...


@dataclass(frozen=True, slots=True)
class SnapshotBars:
    """承認済みの snapshot の研究履歴の partition から足を読む（D30 §5.1・仮置き 14）。

    読み取りの許可の値は渡さない（封印の区分は読めない）。研究履歴でない partition は開かない。
    足の終わりが 2024-01-01 を越える足は捨てる。
    """

    root: Path

    def bars(
        self, snapshot_id: str, series: str, start: datetime, end: datetime
    ) -> Sequence[ChartBar]:
        store = ParquetSnapshotStore(root=self.root)
        readable = store.open_readable(snapshot_id)
        limit = min(end, SEALED_FROM)
        found: dict[datetime, ChartBar] = {}
        for record in readable.manifest.partitions:
            partition = record.partition_id
            if partition.access_class is not AccessClass.RESEARCH_HISTORY:
                continue
            if str(partition.series) != series:
                continue
            if record.interval.end.value <= start or record.interval.start.value >= limit:
                continue
            # 読み取りの許可の値を渡さない（D30 の仮置き 14）。
            for bar in store.read_partition(snapshot_id, partition):
                bar_start, bar_end = bar.interval.start.value, bar.interval.end.value
                if bar_start < start or bar_end > limit:
                    continue
                found[bar_start] = ChartBar(
                    start=bar_start,
                    end=bar_end,
                    open=bar.open.value,
                    high=bar.high.value,
                    low=bar.low.value,
                    close=bar.close.value,
                )
        return [found[key] for key in sorted(found)]


# --- 取引と場面の選び方 ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Trade:
    """取引表の 1 行のうち図に使う項目（D07 §7.3）。"""

    seq: int
    position_id: str
    opportunity_id: str | None
    symbol: str
    side: str
    entry_fill_id: str
    entry_price: Decimal
    entry_at: datetime
    exit_price: Decimal
    exit_at: datetime
    close_cause: str | None
    outcome: str
    profit: Decimal


def median(values: Sequence[Decimal]) -> Fraction:
    """中央値。件数が偶数なら中央の 2 つの平均（D30 の仮置き 25）。

    有理数（`Fraction`）で丸めずに求める。Decimal の算術は文脈の精度で丸まり、呼び出し側の
    文脈によって選ぶ取引が変わりうるため（ADR-0012 のグローバルな文脈への依存の禁止）。
    """
    if not values:
        raise ValueError("median of no values")
    ordered = sorted(Fraction(value) for value in values)
    middle = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def select_scene(trades: Sequence[Trade], outcome: str) -> Trade | None:
    """`outcome` の取引のうち、損益がその中央値に最も近い 1 件（同じ近さなら番号の小さい方）。"""
    pool = [trade for trade in trades if trade.outcome == outcome]
    if not pool:
        return None
    center = median([trade.profit for trade in pool])
    return min(pool, key=lambda trade: (abs(Fraction(trade.profit) - center), trade.seq))


# --- 戦略の宣言から読むこと ----------------------------------------------------------------


def _timeframe_of_series(series: str) -> str:
    parts = series.split("/")
    return parts[1] if len(parts) > 1 else series


def _timeframe_minutes(timeframe: str) -> int:
    """時間足の長さ（分）。`15m`・`1h`・`4h_ny17`・`1d_ny17` の頭の数と単位から読む。"""
    digits = ""
    for char in timeframe:
        if char.isdigit():
            digits += char
            continue
        unit = {"m": 1, "h": 60, "d": 1440}.get(char)
        if digits and unit is not None:
            return int(digits) * unit
        break
    raise ChartInputError(f"時間足 {timeframe!r} の長さを読めない")


def timeframe_name(timeframe: str) -> str:
    return _TIMEFRAME_NAMES.get(timeframe, timeframe)


def _components(strategy: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        str(item.get("instance_id")): item
        for item in strategy.get("components") or []
        if isinstance(item, Mapping)
    }


def _own_series(component: Mapping[str, Any]) -> list[str]:
    """部品が足の確定で動く系列と、市場の入力の系列（`銘柄/時間足/基準`）。"""
    found: list[str] = []
    for trigger in component.get("triggers") or []:
        if isinstance(trigger, Mapping) and trigger.get("when") == "bar_close":
            found.append(str(trigger.get("series")))
    for refs in (component.get("inputs") or {}).values():
        for ref in refs or []:
            text = str(ref)
            if text.startswith("market:"):
                found.append(text[len("market:") :].rpartition(":")[0])
    return found


def _upstream(component: Mapping[str, Any]) -> list[str]:
    names: list[str] = []
    for refs in (component.get("inputs") or {}).values():
        for ref in refs or []:
            text = str(ref)
            if text.startswith("output:"):
                names.append(text[len("output:") :].partition(".")[0])
    return names


def _shortest(series: Sequence[str]) -> str:
    return min(series, key=lambda item: (_timeframe_minutes(_timeframe_of_series(item)), item))


def signal_series(strategy: Mapping[str, Any]) -> str:
    """図の時間足の系列: 役割「入る合図」の部品が動く系列の最も短いもの（D30 の仮置き 6）。

    その部品が足の系列を持たなければ、入力の部品を近い順にたどって最初に見つかった系列を使う。
    """
    trigger = str((strategy.get("roles") or {}).get("trigger") or "")
    instance = trigger.partition(".")[0]
    components = _components(strategy)
    queue = [instance]
    seen: set[str] = set()
    while queue:
        name = queue.pop(0)
        if name in seen or name not in components:
            continue
        seen.add(name)
        own = _own_series(components[name])
        if own:
            return _shortest(own)
        queue.extend(_upstream(components[name]))
    raise ChartInputError("役割「入る合図」の部品の時間足が戦略の宣言から決まらない")


#: 線の置き場: 価格の図に重ねる／価格の図の下の小さな図（D30 §5.4 の 8・仮置き 33）。
PANEL_PRICE = "price"
PANEL_LOWER = "lower"

#: 価格と同じ目盛りの指標の型（価格の図に重ねる）。
_OVERLAY_TYPES = frozenset({PRICE_V1})
#: 価格と目盛りの違う数の指標の型（下の小さな図に出す。仮置き 33）。
_LOWER_TYPES = frozenset({PRICE_OFFSET_V1, RATIO_V1, VOLUME_V1})
#: 指標ではない出力の型（条件の真偽・許可・取引機会・注文・管理など。線にしない）。
_NOT_INDICATOR_TYPES = frozenset(
    {
        CONDITION_STATE_V1,
        MARKET_PERMISSION_V1,
        OPPORTUNITY_V1,
        CONFIRMATION_RESULT_V1,
        ORDER_INTENT_V1,
        PROTECTION_LEVELS_V1,
        MANAGEMENT_ACTION_V1,
        POSITION_CONTEXT_V1,
        ACCOUNT_CONTEXT_V1,
    }
)


@dataclass(frozen=True, slots=True)
class LineSpec:
    """描く指標の線 1 本（D30 §5.4 の 2・8、仮置き 7・28・33）。

    `stepped` は、図より長い時間足の指標（例: 1時間足の図の日足の EMA）。その足が確定した
    時点から次の確定まで同じ値の階段の線にする（先の値を使わない）。
    """

    instance_id: str
    output_name: str
    label: str
    timeframe: str
    stepped: bool
    panel: str = PANEL_PRICE


def _parameter_value(spec: object) -> object:
    return spec.get("value") if isinstance(spec, Mapping) else spec


def trial_assignment(
    manifest: Mapping[str, Any], trial_index: int
) -> dict[tuple[str, str], object]:
    """記録票の試行の割り当て（`trials[].assignment.values`）から、選ばれた試行のパラメータの値。"""
    for trial in manifest.get("trials") or []:
        if not isinstance(trial, Mapping) or trial.get("trial_index") != trial_index:
            continue
        values = (trial.get("assignment") or {}).get("values") or []
        return {
            (str(item[0]), str(item[1])): _parameter_value(item[2])
            for item in values
            if isinstance(item, list) and len(item) == 3
        }
    return {}


@dataclass(frozen=True, slots=True)
class Indicators:
    """戦略の宣言と部品のカタログから機械的に決めた、条件の指標（D30 §5.4 の 8）。

    `lines` は図に出す線、`not_drawn` は図に出していない指標の名前と理由（画面に出す）。
    """

    lines: tuple[LineSpec, ...]
    not_drawn: tuple[str, ...]


def indicator_lines(
    strategy: Mapping[str, Any],
    chart_timeframe: str,
    assignment: Mapping[tuple[str, str], object],
) -> Indicators:
    """戦略の部品の値の出力のうち、数の指標を線にする（宣言の順。カードごとの決め打ちは無い）。

    どの部品が指標かは、部品の一覧（宣言の `components`）とカタログの契約の出力の型だけで
    決める: 価格（`price@v1`）は価格の図に重ね、価格の差・比・量は下の小さな図に出す
    （仮置き 33）。条件の真偽・許可・取引機会などの型は指標ではない。カタログに無い部品と、
    型を知らない値の出力は図に出さず、`not_drawn` に名前と理由を返す。
    """
    chart_minutes = _timeframe_minutes(chart_timeframe)
    lines: list[LineSpec] = []
    not_drawn: list[str] = []
    for instance, component in _components(strategy).items():
        kind = str(component.get("component"))
        try:
            key = ContractKey(kind, int(component["component_version"]))
        except (KeyError, TypeError, ValueError, KernelValueError):
            not_drawn.append(f"{instance}（{kind}）: 部品の版を読めない")
            continue
        registration = INITIAL_CATALOG.get(key)
        if registration is None:
            not_drawn.append(f"{instance}（{kind} 版 {key.version}）: 部品のカタログに無い")
            continue
        own = _own_series(component)
        timeframe = _timeframe_of_series(_shortest(own)) if own else chart_timeframe
        for output_name, spec in registration.contract.outputs.items():
            if spec.kind is not PortKind.VALUE or spec.data_type in _NOT_INDICATOR_TYPES:
                continue
            if spec.data_type in _OVERLAY_TYPES:
                panel = PANEL_PRICE
            elif spec.data_type in _LOWER_TYPES:
                panel = PANEL_LOWER
            else:
                not_drawn.append(
                    f"{instance}.{output_name}（{kind}）: 出力の型 {spec.data_type} を図にする"
                    "決まりが無い"
                )
                continue
            lines.append(
                LineSpec(
                    instance_id=instance,
                    output_name=output_name,
                    label=_line_label(
                        instance, component, output_name, timeframe, assignment, strategy
                    ),
                    timeframe=timeframe,
                    stepped=_timeframe_minutes(timeframe) > chart_minutes,
                    panel=panel,
                )
            )
    return Indicators(tuple(lines), tuple(not_drawn))


def _line_label(
    instance: str,
    component: Mapping[str, Any],
    output_name: str,
    timeframe: str,
    assignment: Mapping[tuple[str, str], object],
    strategy: Mapping[str, Any],
) -> str:
    parameters = component.get("parameters") or {}

    def value(name: str) -> object:
        if (instance, name) in assignment:
            return assignment[(instance, name)]
        return _parameter_value(parameters.get(name))

    kind = str(component.get("component"))
    tf = timeframe_name(timeframe)
    if kind == "ema":
        return f"移動平均線 EMA（{tf}・期間 {value('period')}）"
    if kind == "extreme_price":
        mode = {"MAX": "高値", "MIN": "安値"}.get(str(value("mode")), str(value("mode")))
        return f"直近 {value('lookback')} 本の{mode}（{tf}）"
    if kind == "atr":
        return f"値幅の平均 ATR（{tf}・期間 {value('period')}）"
    label = _swing_label(kind, output_name, tf, value)
    if label is not None:
        return label
    if kind == "buffered_level":
        return f"{_buffer_use(strategy, instance)}（ATR バッファ・{tf}）"
    return f"{instance}.{output_name}（{kind}・{tf}）"


#: D36 の山と谷を使う部品の価格の出力の名前（D36 §4.11。`UP` の向きの名前、`DOWN` は括弧の後）。
_SWING_LINE_NAMES: Final[Mapping[tuple[str, str], tuple[str, str]]] = {
    ("swing_points", "last_high"): ("直近の山", "直近の山"),
    ("swing_points", "last_low"): ("直近の谷", "直近の谷"),
    ("swing_points", "low_since_high"): ("直近の山の後の最安値", "直近の山の後の最安値"),
    ("swing_points", "high_since_low"): ("直近の谷の後の最高値", "直近の谷の後の最高値"),
    ("dow_trend", "key_level"): ("守っている押し安値", "守っている戻り高値"),
    ("fib_retracement", "wave_origin"): ("波の起点", "波の起点"),
    ("fib_retracement", "wave_extreme"): ("波の頂点", "波の頂点"),
    ("fib_retracement", "pullback_extreme"): ("押しの最安値", "戻りの最高値"),
}


def _swing_label(
    kind: str, output_name: str, tf: str, value: Callable[[str], object]
) -> str | None:
    """スイングハイ・スイングロー、ダウ理論のトレンド、フィボナッチ・リトレースメントの線の名前。"""
    if kind == "fib_retracement" and output_name in ("shallow_level", "deep_level"):
        ratio = value("shallow_ratio" if output_name == "shallow_level" else "deep_ratio")
        try:
            percent = (decimal_from_str(repr(ratio)) * 100).normalize()
        except (KernelValueError, TypeError, ValueError):
            return f"フィボナッチ {ratio} の線（{tf}）"
        return f"フィボナッチ {percent:f}% の線（{tf}）"
    names = _SWING_LINE_NAMES.get((kind, output_name))
    if names is None:
        return None
    name = names[1] if str(value("direction")) == "DOWN" else names[0]
    if kind == "swing_points":
        return f"{name}（{tf}・左右 {value('strength')} 本）"
    return f"{name}（{tf}）"


def _buffer_use(strategy: Mapping[str, Any], instance: str) -> str:
    """ATR バッファの水準がどこで使われるか（配線から決める。D36 §4.11 の線の名前の例）。"""
    uses: set[str] = set()
    for item in _components(strategy).values():
        level = (item.get("inputs") or {}).get("level") or []
        if f"output:{instance}.level" not in [str(ref) for ref in level]:
            continue
        kind = str(item.get("component"))
        if kind == "level_stop_loss":
            uses.add("最初のストップロスの水準")
        elif kind in ("trailing_stop", "trailing_stop_with_exit"):
            uses.add("引き上げる損切りの水準")
    if len(uses) == 1:
        return uses.pop()
    return "ずらした水準"


# --- 窓 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Window:
    """描く足の区切り（足の番号の両端を含む区間の並び）と、区間の端で切ったかどうか。"""

    segments: tuple[tuple[int, int], ...]
    cut_at_edge: bool

    @property
    def count(self) -> int:
        return sum(hi - lo + 1 for lo, hi in self.segments)


def _merge(spans: Sequence[tuple[int, int]], lo: int, hi: int) -> tuple[tuple[int, int], ...]:
    clipped = sorted((max(lo, a), min(hi, b)) for a, b in spans if max(lo, a) <= min(hi, b))
    merged: list[tuple[int, int]] = []
    for a, b in clipped:
        if merged and a <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return tuple(merged)


def plan_window(count: int, signal: int, entry: int, exit_: int) -> Window:
    """窓の規則（D30 §5.4 の 1・仮置き 6・30・32）を、基本の窓 → 区間の端で切る → 中略の順に当てる。

    `count` は run の区間（選定区間）の中の足の本数で、番号は 0 から。区間の外の足は無いので、
    基本の窓が番号の外へはみ出すことが「区間の端で切った」ことになる。
    """
    want_lo, want_hi = signal - BEFORE_SIGNAL, exit_ + AFTER_EXIT
    lo, hi = max(0, want_lo), min(count - 1, want_hi)
    cut = want_lo < lo or want_hi > hi
    if hi - lo + 1 <= MAX_BARS:
        return Window(((lo, hi),), cut)
    two = _merge(
        [
            (signal - BEFORE_SIGNAL, entry + AFTER_ENTRY_KEEP),
            (exit_ - AROUND_EXIT_KEEP, exit_ + AFTER_EXIT),
        ],
        lo,
        hi,
    )
    if sum(b - a + 1 for a, b in two) <= MAX_BARS:
        return Window(two, cut)
    three = _merge(
        [
            (signal - BEFORE_SIGNAL, signal + AFTER_SIGNAL_KEEP),
            (entry - AROUND_ENTRY_KEEP, entry + AROUND_ENTRY_KEEP),
            (exit_ - AROUND_EXIT_KEEP, exit_ + AFTER_EXIT),
        ],
        lo,
        hi,
    )
    return Window(three, cut)


def bar_closed_by(bars: Sequence[ChartBar], moment: datetime) -> int | None:
    """`moment` までに確定した最後の足（合図の足）。"""
    index = bisect_right([bar.end for bar in bars], moment) - 1
    return index if index >= 0 else None


def bar_containing(bars: Sequence[ChartBar], moment: datetime) -> int | None:
    """`moment` を含む足（無ければその前の最後の足。約定の足）。"""
    index = bisect_right([bar.start for bar in bars], moment) - 1
    return index if index >= 0 else None


# --- 場面の材料 ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Level:
    """水準の変化 1 つ（`at` からこの値）。"""

    at: datetime
    value: Decimal


@dataclass(frozen=True, slots=True)
class LinePoint:
    at: datetime
    value: Decimal


@dataclass(slots=True)
class Scene:
    """1 つの場面の材料（描く前の形）。"""

    kind: str
    trade: Trade
    signal_at: datetime | None
    stops: list[Level] = field(default_factory=list)
    take_profits: list[Level] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def value_at(
    levels: Sequence[Level | LinePoint], moment: datetime, *, strict: bool
) -> Decimal | None:
    """`moment` の時点の値。`strict` なら `moment` より前、でなければ `moment` 以前の最後の変化。"""
    value: Decimal | None = None
    for level in levels:
        if level.at < moment or (not strict and level.at == moment):
            value = level.value
        else:
            break
    return value


# --- 読み ---------------------------------------------------------------------------------


def _utc(text: object) -> datetime:
    return UtcTime.parse(str(text)).value


def _decimal(text: object, label: str) -> Decimal:
    try:
        return Decimal(str(text))
    except InvalidOperation as exc:
        raise ChartInputError(f"{label} を数として読めない") from exc


def _read_json(path: Path, label: str) -> Mapping[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ChartInputError(f"{label}（{path}）を読めない: {type(exc).__name__}") from exc
    if not isinstance(payload, Mapping):
        raise ChartInputError(f"{label}（{path}）の中身が対応表ではない")
    return payload


_TRADE_COLUMNS = (
    "trade_seq",
    "position_id",
    "opportunity_id",
    "symbol",
    "side",
    "entry_fill_id",
    "entry_price",
    "entry_at_time",
    "exit_price",
    "exit_at_time",
    "close_cause",
    "outcome",
    "trade_profit_amount",
)


def read_trades(runs_root: Path, record: TrialRunRecord) -> list[Trade]:
    """評価の取引表（`runs/<run>/eval/<評価>/TRADES.parquet`）を読む（実装の仮置き 1）。"""
    path = evaluation_directory(
        runs_root, record.run_id, RunEvaluationId(record.run_evaluation_id)
    ) / (f"{EvaluationTable.TRADES.value}.parquet")
    if path.is_symlink() or not path.is_file():
        raise ChartInputError(f"取引表（{path}）が無い")
    try:
        frame = pl.read_parquet(path, columns=list(_TRADE_COLUMNS))
        rows = list(frame.iter_rows(named=True))
    except (OSError, pl.exceptions.PolarsError) as exc:
        raise ChartInputError(f"取引表（{path}）を読めない: {type(exc).__name__}") from exc
    trades: list[Trade] = []
    for row in rows:
        try:
            trades.append(
                Trade(
                    seq=int(row["trade_seq"]),
                    position_id=str(row["position_id"]),
                    opportunity_id=None
                    if row["opportunity_id"] is None
                    else str(row["opportunity_id"]),
                    symbol=str(row["symbol"]),
                    side=str(row["side"]),
                    entry_fill_id=str(row["entry_fill_id"]),
                    entry_price=_decimal(row["entry_price"], "Entry の価格"),
                    entry_at=_utc(row["entry_at_time"]),
                    exit_price=_decimal(row["exit_price"], "Exit の価格"),
                    exit_at=_utc(row["exit_at_time"]),
                    close_cause=None if row["close_cause"] is None else str(row["close_cause"]),
                    outcome=str(row["outcome"]),
                    profit=_decimal(row["trade_profit_amount"], "取引の損益"),
                )
            )
        except (TypeError, ValueError, KernelValueError) as exc:
            raise ChartInputError(f"取引表（{path}）の行を読めない: {type(exc).__name__}") from exc
    return trades


def _spec(table: TraceTable, column: str, kind: ColumnValueKind) -> TraceColumnSpec:
    return TraceColumnSpec(table=table, column=column, value_kind=kind)


def read_trace(
    repository: FileSystemResultRepository,
    record: TrialRunRecord,
    table: TraceTable,
    columns: Sequence[tuple[str, ColumnValueKind]],
) -> list[dict[str, str | None]]:
    """判断履歴の表から列を読む（`fs_store` の読み口。D30 の仮置き 8・19）。"""
    specs = tuple(_spec(table, name, kind) for name, kind in columns)
    result = repository.read_table(record.run_id, table, specs)
    if not result.table_present:
        raise ChartInputError(f"記録の表 {table.value} が run のフォルダに無い")
    if result.missing_columns:
        raise ChartInputError(
            f"記録の表 {table.value} に列 {', '.join(result.missing_columns)} が無い"
        )
    names = [name for name, _ in columns]
    rows: list[dict[str, str | None]] = []
    for row in result.rows:
        rows.append({name: value for name, value in zip(names, row, strict=True)})
    return rows


_S = ColumnValueKind.STRING
_T = ColumnValueKind.TIME
_D = ColumnValueKind.DECIMAL
_I = ColumnValueKind.INT


def signal_times(rows: Sequence[Mapping[str, str | None]]) -> dict[str, datetime]:
    """取引機会ごとの最初の移り変わりの時刻（合図の時刻。D30 §5.1）。"""
    first: dict[str, tuple[datetime, int]] = {}
    for row in rows:
        opportunity = row["opportunity_id"]
        if opportunity is None or row["at_time"] is None:
            continue
        key = (_utc(row["at_time"]), int(row["at_sequence"] or 0))
        if opportunity not in first or key < first[opportunity]:
            first[opportunity] = key
    return {opportunity: key[0] for opportunity, key in first.items()}


def initial_stop(
    trade: Trade,
    fills: Sequence[Mapping[str, str | None]],
    orders: Sequence[Mapping[str, str | None]],
) -> Level | None:
    """入場の約定 → 注文 → 受付条件の初期の損切り（D30 の仮置き 8）。水準は Entry の時刻から。"""
    order_id = next(
        (row["order_id"] for row in fills if row["fill_id"] == trade.entry_fill_id), None
    )
    if order_id is None:
        return None
    stop = next((row["terms_initial_stop"] for row in orders if row["order_id"] == order_id), None)
    if stop is None:
        return None
    return Level(at=trade.entry_at, value=_decimal(stop, "初期の損切り"))


def management_levels(
    trade: Trade, rows: Sequence[Mapping[str, str | None]]
) -> tuple[list[Level], list[Level]]:
    """管理の適用の表から、損切りの更新と利確の水準（適用されたものだけ。時刻の順）。"""
    stops: list[Level] = []
    take_profits: list[Level] = []
    for row in rows:
        if row["position_id"] != trade.position_id or row["application_applied"] != "True":
            continue
        if row["application_at_time"] is None:
            continue
        at = _utc(row["application_at_time"])
        if row["action_kind"] == "UPDATE_STOP":
            value = row["application_rounded_stop_loss"] or row["action_stop_loss"]
            if value is not None:
                stops.append(Level(at, _decimal(value, "損切りの更新")))
        elif row["action_kind"] == "SET_TAKE_PROFIT":
            value = row["application_rounded_take_profit"] or row["action_price"]
            if value is not None:
                take_profits.append(Level(at, _decimal(value, "利確の水準")))
    stops.sort(key=lambda level: level.at)
    take_profits.sort(key=lambda level: level.at)
    return stops, take_profits


def _finite(text: object) -> Decimal | None:
    try:
        value = Decimal(str(text))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def output_value(payload: str) -> Decimal | None:
    """部品の出力の表の `payload` 列から数を取り出す。読めなければ None。

    値の出力は、記録の書き手（`backtest.trace.recorder` の `canonical_text`）が観測の包み
    （`Observation`: `value`・`subject`・`observation_interval`・`freshness_time`）ごと正規化
    エンコード（D02 §9.3）の文字列にしている。価格・価格の差は `{"value": "<十進>"}`、十進は
    `100125e-3` の形（`encode_decimal`）。包まれていない十進の文字列（`plain_decimal`）も読む。
    値は記録から引くだけで、計算し直さない（仮置き 7）。
    """
    plain = _finite(payload.strip())
    if plain is not None:
        return plain
    try:
        data: object = json.loads(payload)
    except ValueError:
        return None
    if isinstance(data, Mapping) and "freshness_time" in data:
        data = data.get("value")
    if isinstance(data, Mapping) and set(data) == {"value"}:
        data = data["value"]
    return _finite(data) if isinstance(data, str) else None


@dataclass(frozen=True, slots=True)
class LineData:
    """線ごとの記録の値（判断の時刻の順）と、数として読めなかった行の数。"""

    points: dict[tuple[str, str], list[LinePoint]]
    unreadable: dict[tuple[str, str], int]


def line_points(rows: Sequence[Mapping[str, str | None]], lines: Sequence[LineSpec]) -> LineData:
    """部品の出力の表から、線ごとの値（判断の時刻の順）。値は記録から引き、計算し直さない。"""
    wanted = {(line.instance_id, line.output_name) for line in lines}
    points: dict[tuple[str, str], list[LinePoint]] = {key: [] for key in wanted}
    unreadable: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (str(row["producer_instance_id"]), str(row["producer_output_name"]))
        if key not in wanted or row["decision_time"] is None or row["payload"] is None:
            continue
        value = output_value(str(row["payload"]))
        if value is None:
            unreadable[key] = unreadable.get(key, 0) + 1
            continue
        points[key].append(LinePoint(_utc(row["decision_time"]), value))
    for items in points.values():
        items.sort(key=lambda point: point.at)
    return LineData(points, unreadable)


def line_value(line: LineSpec, series: Sequence[LinePoint], bar: ChartBar) -> Decimal | None:
    """図の足 1 本に描く線の値（先の値を使わない）。

    - 図と同じか短い時間足の線: その足の終わりまでに出た最後の値（ローソク足と同じ時点）。
    - 図より長い時間足の線（階段）: その足の始めまでに確定した最後の値。長い時間足の足が
      確定した時点（例: 日足の終わり）から次の確定まで同じ値になり、確定より前の足には
      その値を描かない。
    """
    return value_at(series, bar.start if line.stepped else bar.end, strict=False)


# --- 1 つの版の図 ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Result:
    """道具の結末（標準出力に出す文と終了コード）。"""

    code: int
    message: str
    written: Path | None = None
    scenes: int = 0


@dataclass(frozen=True, slots=True)
class Rendered:
    """書く中身: 図のページと、場面ごとの縮小の図（`WIN`・`LOSS` → 単体の SVG。描いた場面だけ）。"""

    page: str
    thumbnails: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RunFacts:
    """run の記録（run manifest）から読む区間と snapshot。"""

    start: datetime
    end: datetime
    snapshot_id: str


def read_run_facts(runs_root: Path, record: TrialRunRecord) -> RunFacts:
    """`runs/<run>/manifest.json` の設定（正規化エンコードの文字列）から区間と snapshot を読む。"""
    path = run_directory(runs_root, record.run_id) / "manifest.json"
    payload = _read_json(path, "run の記録")
    try:
        config = json.loads(str(payload["config"]))
        interval = config["run_interval"]
        return RunFacts(
            start=_utc(interval["start"]),
            end=_utc(interval["end"]),
            snapshot_id=str(config["snapshot_ref"]["snapshot_id"]),
        )
    except (KeyError, TypeError, ValueError, KernelValueError) as exc:
        raise ChartInputError(
            f"run の記録（{path}）の区間を読めない: {type(exc).__name__}"
        ) from exc


def _strategy_of(manifest: Mapping[str, Any]) -> Mapping[str, Any]:
    for item in manifest.get("resolved_files") or []:
        if isinstance(item, Mapping) and item.get("role") == "strategy":
            try:
                data = yaml.safe_load(str(item.get("text") or ""))
            except yaml.YAMLError as exc:
                raise ChartInputError("記録票の戦略宣言を YAML として読めない") from exc
            if isinstance(data, Mapping):
                return data
    raise ChartInputError("記録票に戦略宣言の全文が無い")


def _last_fold(manifest: Mapping[str, Any]) -> int:
    split = manifest.get("split")
    folds = split.get("folds") if isinstance(split, Mapping) else None
    if not folds:
        raise ChartInputError("記録票が探索の実験のもの（fold を持つ）ではない")
    try:
        return max(int(fold["fold_index"]) for fold in folds)
    except (KeyError, TypeError, ValueError) as exc:
        raise ChartInputError("記録票の fold の番号を読めない") from exc


# --- 規則の文（読み戻しの「Entry の条件」「Exit の条件」。D30 §5.4 の 5・7、試験 R7） --------


@dataclass(frozen=True, slots=True)
class RuleText:
    """図に添える規則の文。`conditions` が無ければ `reason` に無い理由（推測の文は書かない）。"""

    conditions: ConditionTexts | None
    reason: str | None = None
    card_id: str | None = None
    place: str | None = None


def _resolved_text(manifest: Mapping[str, Any], role: str) -> str | None:
    for item in manifest.get("resolved_files") or []:
        if isinstance(item, Mapping) and item.get("role") == role:
            text = item.get("text")
            return text if isinstance(text, str) else None
    return None


def card_rule(manifest: Mapping[str, Any], repo_root: Path, experiment: str) -> RuleText:
    """記録票の実験設定の生成の印からカードを引き、読み戻しの「Entry の条件」「Exit の条件」を返す。

    カードは `research/hypotheses/` の `queue/`・`taken/`・`done/` の `<カード>.yaml` のうち、
    バイト列の SHA-256 が生成の印と同じもの（実験を作ったときのカードそのもの。D25 §3.4）。
    カードの識別子と通貨から作る実験の名前（`experiment_id_of`）が、この実験の名前と同じことも
    確かめる。どれかが合わなければ規則の文を出さず、理由だけを返す。文は読み戻しの章 1 と同じ
    関数（`tools.cards.readback.card_conditions`）で作り、図の側で作り足さない。
    """
    text = _resolved_text(manifest, "experiment")
    if text is None:
        return RuleText(None, "記録票に実験設定の全文が無い")
    first = text.split("\n", 1)[0].rstrip("\r")
    matched = _GENERATED_BY.fullmatch(first)
    if matched is None:
        return RuleText(
            None, "この実験はカードから作られていない（カードより前の実験か、手で書いた実験設定）"
        )
    card_id, expected = matched["card"], matched["sha"]
    if CARD_ID_PATTERN.fullmatch(card_id) is None:
        return RuleText(None, "実験設定の生成の印のカードの識別子を読めない")
    places = "・".join(CARD_PLACES)
    changed = False
    for place in CARD_PLACES:
        path = repo_root / HYPOTHESES_DIR / place / f"{card_id}.yaml"
        if path.is_symlink() or not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            return RuleText(None, f"カード {card_id} のファイルを読めない", card_id)
        if hashlib.sha256(raw).hexdigest() != expected:
            changed = True
            continue
        try:
            card = parse_card(raw, path=path.name)
        except CardFormatError:
            return RuleText(
                None, f"カード {card_id} がカードの書式に合わない（読み戻しを作れない）", card_id
            )
        if card.card_id != card_id or experiment_id_of(card_id, card.symbol) != experiment:
            return RuleText(
                None, f"カード {card_id} の識別子と通貨が、この実験の名前と合わない", card_id
            )
        return RuleText(card_conditions(card), None, card_id, place)
    if changed:
        return RuleText(
            None, f"カード {card_id} のファイルが、実験を作ったときの中身と違う", card_id
        )
    return RuleText(
        None, f"カード {card_id} のファイルが置き場（{HYPOTHESES_DIR} の {places}）に無い", card_id
    )


#: 研究の画面の既定の置き場（`<runs-root>` からの相対。`research_viewer` の既定の出力と同じ）。
VIEWER_PAGE = Path("runs") / "viewer" / "index.html"


def viewer_href(runs_root: Path, target: Path, experiment: str, version: int) -> str:
    """図のページ `target` から、研究の画面のその版の「結果」への相対のリンク。"""
    relative = Path(os.path.relpath(runs_root / VIEWER_PAGE, target.parent)).as_posix()
    return f"{relative}#{quote(experiment, safe='')}/{version}/results"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def thumbnail_path(page: Path, kind: str) -> Path:
    """場面 `kind`（`WIN`・`LOSS`）の縮小の図の置き場: 図のページと同じフォルダの `win.svg` など。

    ページが書きかけの名前（`.tmp` で終わる）なら、縮小の図も書きかけの名前（`win.svg.tmp`）。
    """
    suffix = PARTIAL_SUFFIX if page.name.endswith(PARTIAL_SUFFIX) else ""
    return page.parent / f"{SCENE_FILES[kind]}.svg{suffix}"


def write_outputs(target: Path, rendered: Rendered) -> None:
    """図のページと縮小の図を書く。縮小の図を先に書き、図を描いていない場面のファイルは消す。"""
    for kind in SCENE_FILES:
        path = thumbnail_path(target, kind)
        svg = rendered.thumbnails.get(kind)
        if svg is None:
            # 前に書いた古い場面を残さない（研究の画面はファイルの有無だけを見るため）。
            path.unlink(missing_ok=True)
        else:
            _write(path, svg)
    _write(target, rendered.page)


def build(
    runs_root: Path,
    experiment: str,
    version: int,
    bars: BarSource,
    out: Path | None = None,
    *,
    repo_root: Path | None = None,
) -> Result:
    """1 つの実験の版の図を作る。失敗は `ChartInputError` で知らせる（何も書かない）。

    `repo_root` はカードの置き場（`research/hypotheses/`）を持つリポジトリ。既定は `runs_root`。
    """
    directory = experiment_directory(runs_root, experiment, version)
    target = out or directory / "charts" / "index.html"
    manifest = _read_json(directory / "experiment_manifest.json", "実験の記録票")
    last = _last_fold(manifest)
    try:
        selection = read_selections(directory, VARIANT).get(last)
    except (KernelValueError, ValueError) as exc:
        raise ChartInputError(f"選定記録を読めない: {type(exc).__name__}") from exc
    if selection is None:
        raise ChartInputError(f"最後の fold（fold {last}）の選定記録がまだ無い")
    title = f"{experiment} 版 {version}"
    back = viewer_href(runs_root, target, experiment, version)
    if selection.selected_trial_index is None:
        # ほかの fold・試行で代えない（D30 の仮置き 31）。
        sentence = "最後の fold で選ばれた試行が無いので図が無い。"
        write_outputs(target, Rendered(render_empty(title, sentence, back_href=back)))
        return Result(EXIT_OK, f"トレードの図を書き出した: {target.resolve()}（場面 0 件）", target)
    trial = selection.selected_trial_index
    try:
        _, runs = read_unit_records(directory, VARIANT)
    except (KernelValueError, ValueError) as exc:
        raise ChartInputError(f"試行記録を読めない: {type(exc).__name__}") from exc
    unit = TrialUnitKey(variant=VARIANT, fold_index=last, phase=TrialPhase.TRAIN, trial_index=trial)
    record = runs.get(unit)
    if record is None:
        raise ChartInputError(f"fold {last} の試行 {trial} の選定区間の試行記録が無い")
    run_dir = run_directory(runs_root, record.run_id)
    if not run_dir.is_dir():
        # 消された後。すでにある図を上書きしない（D30 §5.2・仮置き 31）。
        return Result(EXIT_OK, f"run のフォルダが無いので作れない: {run_dir}（図は書かない）")
    facts = read_run_facts(runs_root, record)
    if facts.end > SEALED_FROM:
        return Result(
            EXIT_SEALED, "run の区間が 2024-01-01 以降にかかるので図を作らない（何も書かない）"
        )
    strategy = _strategy_of(manifest)
    series = signal_series(strategy)
    chart_timeframe = _timeframe_of_series(series)
    indicators = indicator_lines(strategy, chart_timeframe, trial_assignment(manifest, trial))
    lines = list(indicators.lines)

    trades = read_trades(runs_root, record)
    chosen = [
        (kind, trade)
        for kind in ("WIN", "LOSS")
        if (trade := select_scene(trades, kind)) is not None
    ]
    scenes: list[Scene] = []
    data = LineData({}, {})
    chart_bars: Sequence[ChartBar] = []
    if chosen:
        repository = FileSystemResultRepository(root=runs_root)
        signals = signal_times(
            read_trace(
                repository,
                record,
                TraceTable.OPPORTUNITY_TRANSITIONS,
                [("opportunity_id", _S), ("at_time", _T), ("at_sequence", _I)],
            )
        )
        fills = read_trace(
            repository, record, TraceTable.FILLS, [("fill_id", _S), ("order_id", _S)]
        )
        orders = read_trace(
            repository, record, TraceTable.ORDERS, [("order_id", _S), ("terms_initial_stop", _D)]
        )
        management = read_trace(
            repository,
            record,
            TraceTable.MANAGEMENT_APPLICATIONS,
            [
                ("position_id", _S),
                ("action_kind", _S),
                ("action_price", _D),
                ("action_stop_loss", _D),
                ("application_at_time", _T),
                ("application_applied", _S),
                ("application_rounded_take_profit", _D),
                ("application_rounded_stop_loss", _D),
            ],
        )
        if lines:
            data = line_points(
                read_trace(
                    repository,
                    record,
                    TraceTable.OUTPUTS,
                    [
                        ("producer_instance_id", _S),
                        ("producer_output_name", _S),
                        ("decision_time", _T),
                        ("payload", _S),
                    ],
                ),
                lines,
            )
        for kind, trade in chosen:
            scene = Scene(
                kind=kind,
                trade=trade,
                signal_at=None
                if trade.opportunity_id is None
                else signals.get(trade.opportunity_id),
            )
            first = initial_stop(trade, fills, orders)
            updates, scene.take_profits = management_levels(trade, management)
            scene.stops = ([first] if first is not None else []) + updates
            if first is None:
                scene.notes.append(
                    "受付条件に初期の損切りが見つからないので、初期の損切りを描かない。"
                )
            if scene.signal_at is None:
                scene.notes.append(
                    "取引機会の記録が見つからないので、合図の矢印を描かず、窓は Entry から数える。"
                )
            scenes.append(scene)
        chart_bars = bars.bars(facts.snapshot_id, series, facts.start, min(facts.end, SEALED_FROM))
        if not chart_bars:
            raise ChartInputError(f"snapshot に系列 {series} の選定区間の足が無い")
    rendered = render_chart(
        title=title,
        rule=card_rule(manifest, repo_root or runs_root, experiment),
        version=version,
        fold=last,
        trial=trial,
        run_id=str(record.run_id),
        timeframe=chart_timeframe,
        bars=chart_bars,
        scenes=scenes,
        lines=lines,
        data=data,
        not_drawn=indicators.not_drawn,
        missing={kind for kind in ("WIN", "LOSS")} - {kind for kind, _ in chosen},
        back_href=back,
    )
    write_outputs(target, rendered)
    return Result(
        EXIT_OK,
        f"トレードの図を書き出した: {target.resolve()}（場面 {len(scenes)} 件）",
        target,
        len(scenes),
    )


# --- 描く -----------------------------------------------------------------------------------


def _esc(value: object) -> str:
    return html.escape(str(value))


def _price_text(value: Decimal) -> str:
    return format(value.normalize(kernel_context()), "f")


def _pip(symbol: str) -> Decimal:
    """pip の大きさ: 円の組は 0.01、それ以外は 0.0001（研究の画面の仮置き 5 と同じ慣行）。"""
    return Decimal("0.01") if symbol[3:] == "JPY" else Decimal("0.0001")


def pips_text(trade: Trade) -> str:
    direction = Decimal(1) if trade.side == "BUY" else Decimal(-1)
    # 表示だけの算術も、プロセスの既定の文脈ではなくカーネルの文脈で行う（ADR-0012）。
    with localcontext(kernel_context()):
        pips = (trade.exit_price - trade.entry_price) * direction / _pip(trade.symbol)
        rounded = pips.quantize(Decimal("0.1"))
    return f"{rounded:+} pips"


def _time_text(moment: datetime) -> str:
    utc = moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M")
    jst = moment.astimezone(JST).strftime("%Y-%m-%d %H:%M")
    return f"{utc} UTC（日本時間 {jst}）"


def holding_text(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    parts = [
        f"{days} 日" if days else "",
        f"{hours} 時間" if hours else "",
        f"{mins} 分" if mins else "",
    ]
    return " ".join(part for part in parts if part) or "0 分"


@dataclass(frozen=True, slots=True)
class _Slot:
    """横軸の 1 区画（足 1 本、または中略）。"""

    bar: int | None
    omitted: int = 0
    omitted_from: datetime | None = None
    omitted_to: datetime | None = None


def _slots(bars: Sequence[ChartBar], window: Window) -> list[_Slot]:
    slots: list[_Slot] = []
    previous: int | None = None
    for lo, hi in window.segments:
        if previous is not None and lo > previous + 1:
            slots.append(
                _Slot(
                    bar=None,
                    omitted=lo - previous - 1,
                    omitted_from=bars[previous + 1].start,
                    omitted_to=bars[lo - 1].end,
                )
            )
        slots.extend(_Slot(bar=index) for index in range(lo, hi + 1))
        previous = hi
    return slots


_LINE_CLASSES = ("l0", "l1", "l2", "l3", "l4")
_GAP_UNITS = 3
_PLOT_TOP = 36
_PLOT_HEIGHT = 380
#: 下の小さな図（価格と目盛りの違う指標。仮置き 33）の高さと間隔。
_SUB_HEIGHT = 96
_SUB_GAP = 16
_AXIS_WIDTH = 78
_TIME_AXIS = 34


def _runs_of(indices: Sequence[int]) -> list[list[int]]:
    """続いた足の番号のまとまり（線を中略の前後で切る）。"""
    groups: list[list[int]] = []
    for index in indices:
        if groups and index == groups[-1][-1] + 1:
            groups[-1].append(index)
        else:
            groups.append([index])
    return groups


def _line_svg(
    line: LineSpec,
    per_bar: Mapping[int, Decimal],
    shown: Sequence[int],
    centers: Mapping[int, float],
    unit: float,
    y: Callable[[Decimal | float], float],
    css: str,
) -> list[str]:
    """1 本の線の polyline（中略の前後で切る。階段の線は足の幅いっぱいに同じ値）。"""
    out: list[str] = []
    for group in _runs_of([index for index in shown if index in per_bar]):
        coords: list[str] = []
        for index in group:
            yy = y(per_bar[index])
            if line.stepped:
                coords.append(f"{centers[index] - unit / 2:.1f},{yy:.1f}")
                coords.append(f"{centers[index] + unit / 2:.1f},{yy:.1f}")
            else:
                coords.append(f"{centers[index]:.1f},{yy:.1f}")
        if len(coords) == 1:
            coords.append(coords[0])
        out.append(
            f"<polyline class='line {css}{' stepped' if line.stepped else ''}' "
            f"data-line='{_esc(line.instance_id)}.{_esc(line.output_name)}' "
            f"points='{' '.join(coords)}' data-panel='{line.panel}'>"
            f"<title>{_esc(line.label)}</title></polyline>"
        )
    return out


def _range(values: Sequence[Decimal]) -> tuple[float, float]:
    low, high = float(min(values)), float(max(values))
    pad = (high - low) * 0.06 or max(abs(high) * 0.001, 1e-6)
    return low - pad, high + pad


def _scaler(
    low: float, high: float, top: float, height: float
) -> Callable[[Decimal | float], float]:
    """値 → 縦の位置（`top` から `height` の幅に `low`〜`high` を当てる）。"""

    def scale(value: Decimal | float) -> float:
        return top + (high - float(value)) / (high - low) * height

    return scale


def _scene_svg(
    bars: Sequence[ChartBar],
    window: Window,
    scene: Scene,
    indices: tuple[int | None, int, int],
    lines: Sequence[LineSpec],
    points: Mapping[tuple[str, str], Sequence[LinePoint]],
    timeframe: str,
) -> str:
    signal, entry, exit_ = indices
    trade = scene.trade
    slots = _slots(bars, window)
    units = sum(_GAP_UNITS if slot.bar is None else 1 for slot in slots)
    unit = max(3.0, min(12.0, 900.0 / units))
    width = units * unit + _AXIS_WIDTH + 12
    lower = [line for line in lines if line.panel == PANEL_LOWER]
    sub_tops = [
        _PLOT_TOP + _PLOT_HEIGHT + _SUB_GAP + number * (_SUB_HEIGHT + _SUB_GAP)
        for number in range(len(lower))
    ]
    bottom = sub_tops[-1] + _SUB_HEIGHT if sub_tops else _PLOT_TOP + _PLOT_HEIGHT
    height = bottom + _TIME_AXIS
    css_of = {
        (line.instance_id, line.output_name): _LINE_CLASSES[number % len(_LINE_CLASSES)]
        for number, line in enumerate(lines)
    }

    # 横の位置（足の番号 → 区画の中心）。
    centers: dict[int, float] = {}
    gaps: list[tuple[float, float, _Slot]] = []
    x = 6.0
    for slot in slots:
        span = unit * (_GAP_UNITS if slot.bar is None else 1)
        if slot.bar is None:
            gaps.append((x, x + span, slot))
        else:
            centers[slot.bar] = x + span / 2
        x += span
    plot_right = x

    shown = [slot.bar for slot in slots if slot.bar is not None]
    held = [index for index in shown if entry <= index <= exit_]
    line_values: dict[tuple[str, str], dict[int, Decimal]] = {}
    for line in lines:
        key = (line.instance_id, line.output_name)
        series = points.get(key, ())
        line_values[key] = {
            index: value
            for index in shown
            if (value := line_value(line, series, bars[index])) is not None
        }
    values: list[Decimal] = []
    for index in shown:
        values.extend((bars[index].high, bars[index].low))
    values.extend((trade.entry_price, trade.exit_price))
    for line in lines:
        if line.panel == PANEL_PRICE:
            values.extend(line_values[(line.instance_id, line.output_name)].values())
    stop_values = {
        index: value
        for index in held
        if (value := value_at(scene.stops, bars[index].end, strict=True)) is not None
    }
    tp_values = {
        index: value
        for index in held
        if (value := value_at(scene.take_profits, bars[index].end, strict=True)) is not None
    }
    values.extend(stop_values.values())
    values.extend(tp_values.values())
    low, high = _range(values)
    y = _scaler(low, high, _PLOT_TOP, _PLOT_HEIGHT)

    out: list[str] = [
        f"<svg class='chart' viewBox='0 0 {width:.0f} {height}' role='img' "
        f"aria-label='{_esc(timeframe_name(timeframe))}のローソク足と取引の印'>",
        "<defs>"
        + "".join(
            f"<marker id='{name}' viewBox='0 0 8 8' refX='7' refY='4' markerWidth='7' "
            f"markerHeight='7' orient='auto-start-reverse'><path d='M0,0 L8,4 L0,8 z' "
            f"class='{css}'/></marker>"
            for name, css in (("ah", "arrowhead"), ("ah-signal", "arrowhead signal"))
        )
        + "</defs>",
        f"<rect class='plot' x='0' y='{_PLOT_TOP - 6}' width='{plot_right + 6:.1f}' "
        f"height='{_PLOT_HEIGHT + 12}'/>",
    ]
    # 価格の目盛り（右側）。
    digits = 3 if trade.symbol[3:] == "JPY" else 5
    for step in range(6):
        tick = low + (high - low) * step / 5
        yy = y(tick)
        out.append(
            f"<line class='grid' x1='0' x2='{plot_right:.1f}' y1='{yy:.1f}' y2='{yy:.1f}'/>"
            f"<text class='axis' x='{plot_right + 8:.1f}' y='{yy + 4:.1f}'>"
            f"{tick:.{digits}f}</text>"
        )
    # 時刻の目盛り（いちばん下。UTC）。
    label_every = max(1, len(shown) // 6)
    daily = _timeframe_minutes(timeframe) >= 1440
    for position, index in enumerate(shown):
        if position % label_every:
            continue
        moment = bars[index].start
        text = moment.strftime("%Y-%m-%d") if daily else moment.strftime("%m-%d %H:%M")
        anchor = "start" if position == 0 else "middle"
        out.append(
            f"<text class='axis' x='{centers[index]:.1f}' y='{bottom + 22}' "
            f"text-anchor='{anchor}'>{_esc(text)}</text>"
        )
    # 中略（下の小さな図まで縦の破線を通す）。
    for left, right, slot in gaps:
        middle = (left + right) / 2
        detail = (
            f"中略 {slot.omitted} 本: {_time_text(slot.omitted_from)} 〜 "
            f"{_time_text(slot.omitted_to)}"
            if slot.omitted_from and slot.omitted_to
            else f"中略 {slot.omitted} 本"
        )
        out.append(
            f"<g class='gap'><title>{_esc(detail)}</title>"
            f"<line x1='{left + 1:.1f}' x2='{left + 1:.1f}' y1='{_PLOT_TOP}' "
            f"y2='{bottom}'/><line x1='{right - 1:.1f}' x2='{right - 1:.1f}' "
            f"y1='{_PLOT_TOP}' y2='{bottom}'/>"
            f"<text x='{middle:.1f}' y='{_PLOT_TOP + _PLOT_HEIGHT / 2:.1f}' text-anchor='middle' "
            f"transform='rotate(-90 {middle:.1f} {_PLOT_TOP + _PLOT_HEIGHT / 2:.1f})'>"
            f"中略 {slot.omitted} 本</text></g>"
        )
    # 重ね順（D30 §5.4 の 10）: 指標の線 → ローソク足 → 損切り・利確 → 矢印と印。
    # 価格の図に重ねる線（薄く、ローソク足の下）。
    for line in lines:
        if line.panel != PANEL_PRICE:
            continue
        key = (line.instance_id, line.output_name)
        out.extend(_line_svg(line, line_values[key], shown, centers, unit, y, css_of[key]))
    # ローソク足（図の中で最も濃い要素）。
    body = max(1.0, unit * 0.6)
    for index in shown:
        bar = bars[index]
        cx = centers[index]
        tone = "up" if bar.close >= bar.open else "down"
        top, bottom_ = y(max(bar.open, bar.close)), y(min(bar.open, bar.close))
        out.append(
            f"<g class='candle {tone}'><title>{_esc(_time_text(bar.start))} 始 {bar.open} 高 "
            f"{bar.high} 安 {bar.low} 終 {bar.close}</title>"
            f"<line x1='{cx:.1f}' x2='{cx:.1f}' y1='{y(bar.high):.1f}' y2='{y(bar.low):.1f}'/>"
            f"<rect x='{cx - body / 2:.1f}' y='{top:.1f}' width='{body:.1f}' "
            f"height='{max(1.0, bottom_ - top):.1f}'/></g>"
        )
    # 損切り・利確（保有中の足だけ。段の線）。
    for css, label, per_bar in (("stop", "損切り", stop_values), ("tp", "利確", tp_values)):
        for group in _runs_of([index for index in held if index in per_bar]):
            coords = []
            for index in group:
                yy = y(per_bar[index])
                coords.append(f"{centers[index] - unit / 2:.1f},{yy:.1f}")
                coords.append(f"{centers[index] + unit / 2:.1f},{yy:.1f}")
            out.append(
                f"<polyline class='level {css}' points='{' '.join(coords)}'>"
                f"<title>{label}</title></polyline>"
            )
    # 矢印: 合図・Entry・Exit。
    if signal is not None and signal in centers:
        cx = centers[signal]
        tip = y(bars[signal].high) - 4
        tail = max(14.0, tip - 26)
        out.append(
            f"<g class='mark signal' data-mark='signal' data-bar='{signal}'>"
            f"<line x1='{cx:.1f}' x2='{cx:.1f}' y1='{tail:.1f}' y2='{tip:.1f}' "
            "marker-end='url(#ah-signal)'/>"
            f"<text x='{cx:.1f}' y='{tail - 4:.1f}' text-anchor='middle'>合図</text></g>"
        )
    cause = close_cause_text(trade.close_cause)
    for name, label, index, price, anchor, offset in (
        ("entry", "Entry", entry, trade.entry_price, "end", -1),
        ("exit", f"Exit（{cause}）", exit_, trade.exit_price, "start", 1),
    ):
        if index not in centers:
            continue
        cx, yy = centers[index], y(price)
        tail_x = cx + offset * 34
        out.append(
            f"<g class='mark {name}' data-mark='{name}' data-bar='{index}'>"
            f"<line x1='{tail_x:.1f}' x2='{cx + offset * 3:.1f}' y1='{yy:.1f}' y2='{yy:.1f}' "
            "marker-end='url(#ah)'/>"
            f"<circle cx='{cx:.1f}' cy='{yy:.1f}' r='3'/>"
            f"<text x='{tail_x + offset * 4:.1f}' y='{yy + 4:.1f}' text-anchor='{anchor}'>"
            f"{_esc(label)}</text></g>"
        )
    # 下の小さな図（価格と目盛りの違う指標。1 本に 1 つ、それぞれの目盛り。仮置き 33）。
    for line, sub_top in zip(lower, sub_tops, strict=True):
        key = (line.instance_id, line.output_name)
        per_bar = line_values[key]
        sub_low, sub_high = _range(list(per_bar.values()))
        sub_y = _scaler(sub_low, sub_high, sub_top, _SUB_HEIGHT)

        out.append(
            f"<g class='sub' data-sub='{_esc(line.instance_id)}.{_esc(line.output_name)}'>"
            f"<rect class='plot' x='0' y='{sub_top - 4}' width='{plot_right + 6:.1f}' "
            f"height='{_SUB_HEIGHT + 8}'/>"
        )
        for step in range(3):
            tick = sub_low + (sub_high - sub_low) * step / 2
            yy = sub_y(tick)
            out.append(
                f"<line class='grid' x1='0' x2='{plot_right:.1f}' y1='{yy:.1f}' y2='{yy:.1f}'/>"
                f"<text class='axis' x='{plot_right + 8:.1f}' y='{yy + 4:.1f}'>"
                f"{tick:.{digits}f}</text>"
            )
        out.append(f"<text class='sub-label' x='8' y='{sub_top + 12}'>{_esc(line.label)}</text>")
        out.extend(_line_svg(line, per_bar, shown, centers, unit, sub_y, css_of[key]))
        out.append("</g>")
    out.append("</svg>")
    return "".join(out)


_KIND_TITLES: Mapping[str, str] = {"WIN": "勝ちの場面", "LOSS": "負けの場面"}


def close_cause_text(cause: str | None) -> str:
    """決済の理由の平易な日本語。対応の表に無い値は値のまま（推測の訳を付けない）。"""
    if cause is None:
        return NO_CLOSE_CAUSE
    return CLOSE_CAUSE_TEXTS.get(cause, cause)


def story_html(trade: Trade, signal_at: datetime | None, signal_close: Decimal | None) -> str:
    """場面の説明: 合図 → Entry → Exit の時刻・価格・決済の理由を 3 行で（D30 §5.4 の 5）。"""
    side = _SIDE_NAMES.get(trade.side, trade.side)
    if signal_at is None:
        signal = "取引機会の記録が無い（合図の時刻が分からない）。"
    else:
        close = "" if signal_close is None else f"（合図の足の終値 {_price_text(signal_close)}）"
        signal = f"{_time_text(signal_at)}: 取引機会が生まれた{close}。"
    steps = [
        ("合図", signal),
        ("Entry", f"{_time_text(trade.entry_at)}: {_price_text(trade.entry_price)} で{side}。"),
        (
            "Exit",
            f"{_time_text(trade.exit_at)}: {_price_text(trade.exit_price)} で決済。"
            f"理由: {close_cause_text(trade.close_cause)}。",
        ),
    ]
    items = "".join(f"<li><b>{_esc(name)}</b> {_esc(text)}</li>" for name, text in steps)
    return f"<ol class='story'>{items}</ol>"


def _scene_html(
    bars: Sequence[ChartBar],
    scene: Scene,
    lines: Sequence[LineSpec],
    data: LineData,
    timeframe: str,
) -> tuple[str, str | None]:
    """場面の節の HTML と、その場面の図の SVG（図を描かなかった場面は None）。"""
    points = data.points
    trade = scene.trade
    notes = list(scene.notes)
    entry = bar_containing(bars, trade.entry_at)
    exit_ = bar_containing(bars, trade.exit_at)
    signal = None if scene.signal_at is None else bar_closed_by(bars, scene.signal_at)
    if scene.signal_at is not None and signal is None:
        notes.append("合図の足が選定区間の足の中に無いので、合図の矢印を描かない。")
    # 合図・Entry・Exit は場面の説明（story）に出すので、表には重ねない。
    rows = [
        ("取引の番号", str(trade.seq)),
        ("向き", _SIDE_NAMES.get(trade.side, trade.side)),
        ("結果", _OUTCOME_NAMES.get(trade.outcome, trade.outcome)),
        ("値幅", pips_text(trade)),
        ("保有時間", holding_text(trade.exit_at - trade.entry_at)),
        (
            "損切り",
            " → ".join(_price_text(level.value) for level in scene.stops) or "記録なし",
        ),
        (
            "利確",
            " → ".join(_price_text(level.value) for level in scene.take_profits)
            or "置かれていない",
        ),
    ]
    table = "".join(f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>" for k, v in rows)
    head = (
        f"<section class='scene' id='{SCENE_FILES[scene.kind]}'><h2>{_KIND_TITLES[scene.kind]}</h2>"
        + story_html(trade, scene.signal_at, None if signal is None else bars[signal].close)
    )
    if entry is None or exit_ is None:
        notes.append("Entry か Exit の足が選定区間の足の中に無いので、図を描かない。")
        note_html = "".join(f"<li>{_esc(note)}</li>" for note in notes)
        return (
            f"{head}<table class='kv'><tbody>{table}</tbody></table>"
            f"<ul class='notes'>{note_html}</ul></section>"
        ), None
    start = signal if signal is not None else entry
    window = plan_window(len(bars), min(start, entry), entry, exit_)
    if window.cut_at_edge:
        notes.append("選定区間の端で切った（区間の外の足は描かない）。")
    gaps = [slot for slot in _slots(bars, window) if slot.bar is None]
    for slot in gaps:
        if slot.omitted_from is not None and slot.omitted_to is not None:
            notes.append(
                f"中略 {slot.omitted} 本: {_time_text(slot.omitted_from)} 〜 "
                f"{_time_text(slot.omitted_to)}"
            )
    # 窓の中に記録の値が 1 つも無い線は描かず、凡例にも出さない（無いことは注記に書く）。
    shown = [index for lo, hi in window.segments for index in range(lo, hi + 1)]
    visible: list[LineSpec] = []
    for line in lines:
        key = (line.instance_id, line.output_name)
        series = points.get(key, ())
        unreadable = data.unreadable.get(key, 0)
        if any(line_value(line, series, bars[index]) is not None for index in shown):
            visible.append(line)
            if unreadable:
                # 一部だけ読めないときも黙って消さない（D30 §5.4 の 8）。
                notes.append(
                    f"{line.label} は、記録の出力のうち {unreadable} 件を数として読めないので、"
                    "その値を飛ばして描いた。"
                )
        elif unreadable and not series:
            notes.append(f"{line.label} は、記録の出力を数として読めないので描かない。")
        else:
            unread = (
                f"（ほかに数として読めない記録の出力が {unreadable} 件ある）" if unreadable else ""
            )
            notes.append(f"{line.label} は、この窓の中に記録の出力が無いので描かない。{unread}")
    lines = visible
    if any(line.stepped for line in lines):
        notes.append(
            "階段の線は図より長い時間足の指標。その足が確定した時点から次の確定まで同じ値で、"
            "確定より前の足には描かない（先の値を使わない）。"
        )
    svg = _scene_svg(bars, window, scene, (signal, entry, exit_), lines, points, timeframe)
    legend = [
        "<li><span class='sw candle-sw'></span>"
        f"ローソク足（{_esc(timeframe_name(timeframe))}）</li>"
    ]
    for number, line in enumerate(lines):
        css = _LINE_CLASSES[number % len(_LINE_CLASSES)]
        shape = "階段の線" if line.stepped else "線"
        place = "、下の図" if line.panel == PANEL_LOWER else ""
        legend.append(
            f"<li><span class='sw {css}'></span>{_esc(line.label)}（{shape}{place}）</li>"
        )
    legend.append("<li><span class='sw stop'></span>損切りの水準</li>")
    legend.append("<li><span class='sw tp'></span>利確の水準</li>")
    legend.append("<li><span class='sw signal'></span>矢印: 合図・Entry・Exit</li>")
    note_html = "".join(f"<li>{_esc(note)}</li>" for note in notes)
    return (
        f"{head}<div class='chart-wrap'>{svg}</div>"
        f"<ul class='legend'>{''.join(legend)}</ul>"
        f"<table class='kv'><tbody>{table}</tbody></table>"
        + (f"<ul class='notes'>{note_html}</ul>" if notes else "")
        + "</section>"
    ), svg


def _missing_text(missing: set[str]) -> str:
    if missing == {"WIN", "LOSS"}:
        return "取引が無い。"
    if missing == {"WIN"}:
        return "勝ちの取引が無い。"
    if missing == {"LOSS"}:
        return "負けの取引が無い。"
    return ""


def _condition_rows(lines: Sequence[Line]) -> str:
    """機械の文の行（読み戻しの章 1 と同じ文・同じ言い換え）。行が無ければ「なし」。"""
    if not lines:
        return "<p class='missing'>なし</p>"
    rows = []
    for line in lines:
        alternatives = "".join(
            f"<div class='alt'>言い換え（同じ意味）: {_esc(text)}</div>"
            for text in line.alternatives
        )
        rows.append(
            f"<tr data-key='{_esc(line.key)}'><th>{_esc(line.label)}</th>"
            f"<td>{_esc(line.text)}{alternatives}</td></tr>"
        )
    return f"<table class='conditions'><tbody>{''.join(rows)}</tbody></table>"


#: 図に出していない指標があるときに、規則の欄の下に出す 1 行の案内（D30 の仮置き 40）。
NOT_DRAWN_NOTE = "図に出していない条件の指標がある（下の「この図について」）。"


def rule_html(rule: RuleText, version: int, *, has_not_drawn: bool = False) -> str:
    """規則の文の欄（D30 §5.4 の 5・7、試験 R7）。読み戻しの機械の文をそのまま出す。

    `has_not_drawn` なら、欄の下に「この図について」への 1 行の案内を足す（仮置き 40）。
    """
    parts = ["<section class='strategy-rule'><h2>この戦略の規則</h2>"]
    if rule.conditions is None:
        parts.append(f"<p class='missing'>規則の文が無い: {_esc(rule.reason)}。</p>")
    else:
        conditions = rule.conditions
        parts.append(f"<h3>Entry の条件</h3>{_condition_rows(conditions.entry)}")
        parts.append(f"<h3>Exit の条件</h3>{_condition_rows(conditions.exit)}")
        if conditions.problems:
            items = "".join(f"<li>{_esc(item)}</li>" for item in conditions.problems)
            parts.append(
                "<p class='missing'>説明を出せない部品がある（推測の文は書かない）:</p>"
                f"<ul class='notes'>{items}</ul>"
            )
        parts.append(
            f"<p class='source'>出どころ: カード <code>{_esc(rule.card_id)}</code>"
            f"（<code>{_esc(HYPOTHESES_DIR)}/{_esc(rule.place)}/</code>）の読み戻しの"
            "「Entry の条件」「Exit の条件」（カードと部品の説明から機械が作った文。AI は書いて"
            "いない）。</p>"
        )
        if version > 1:
            parts.append(
                f"<p class='source'>この実験の版 {version} は、改善の変更の提案を経た版。"
                "この文はカード（版 1 の戦略）から作った文で、その後の変更を反映していない。</p>"
            )
    if has_not_drawn:
        parts.append(f"<p class='not-drawn-note'>{_esc(NOT_DRAWN_NOTE)}</p>")
    parts.append("</section>")
    return "".join(parts)


def not_drawn_html(not_drawn: Sequence[str]) -> str:
    """図に出していない条件の指標の欄（D30 §5.4 の 8）。無ければ空。"""
    if not not_drawn:
        return ""
    items = "".join(f"<li>{_esc(item)}</li>" for item in not_drawn)
    return (
        "<section class='not-drawn'><h3>図に出していない条件の指標</h3>"
        f"<ul class='notes'>{items}</ul></section>"
    )


def about_html(intro: str, not_drawn: Sequence[str]) -> str:
    """閉じた「この図について」（D30 の仮置き 40）: 前置きと、図に出していない条件の指標。"""
    return (
        "<details class='about' id='about'><summary>この図について</summary>"
        f"<div class='body'>{intro}{not_drawn_html(not_drawn)}</div></details>"
    )


_SVG_NS = "http://www.w3.org/2000/svg"


def standalone_svg(svg: str) -> str | None:
    """図のページの場面の SVG を、そのまま単体のファイル（縮小の図）にする（D30 の仮置き 41）。

    絵は変えない: 開きのタグに名前空間と大きさ（`viewBox` と同じ）を足し、色と線の太さの
    CSS（図のページと同じ値。明るい配色と暗い配色）を中に入れるだけ。研究の画面は `<img>` で
    載せるので、ページの CSS は届かない。開きのタグを読めなければ None（縮小の図だけを
    諦め、図のページは書く）。
    """
    head, _, rest = svg.partition(">")
    match = re.search(r"viewBox='0 0 (\d+) (\d+)'", head)
    if not head.startswith("<svg ") or not rest or match is None:
        return None
    size = f" width='{match[1]}' height='{match[2]}'"
    return (
        f"<svg xmlns='{_SVG_NS}'{size} {head[len('<svg ') :]}>"
        f"<style><![CDATA[\n{_COLORS}{_SVG_FONT}{_SVG_CSS}]]></style>{rest}\n"
    )


def render_chart(
    *,
    title: str,
    rule: RuleText,
    version: int,
    fold: int,
    trial: int,
    run_id: str,
    timeframe: str,
    bars: Sequence[ChartBar],
    scenes: Sequence[Scene],
    lines: Sequence[LineSpec],
    data: LineData,
    not_drawn: Sequence[str],
    missing: set[str],
    back_href: str | None = None,
) -> Rendered:
    """図のページと縮小の図（D30 §13.3・仮置き 40・41）。

    順: 規則 →（取引が無い旨）→ 勝ちの場面 → 負けの場面 → 閉じた「この図について」。
    """
    intro = (
        f"<p>標準の組・最後の fold（fold {fold}）で選ばれた試行 {trial} の、選定区間の run"
        f"（<code>{_esc(run_id[:12])}</code>…）の取引から 2 場面を選んだ。"
        f"図の時間足は {_esc(timeframe_name(timeframe))}、時刻の目盛りは UTC。金額は出さない。</p>"
    )
    body = [rule_html(rule, version, has_not_drawn=bool(not_drawn))]
    if _missing_text(missing):
        body.append(f"<p class='missing'>{_esc(_missing_text(missing))}</p>")
    thumbnails: dict[str, str] = {}
    for scene in scenes:
        section, svg = _scene_html(bars, scene, lines, data, timeframe)
        body.append(section)
        thumb = None if svg is None else standalone_svg(svg)
        if thumb is not None:
            thumbnails[scene.kind] = thumb
    body.append(about_html(intro, not_drawn))
    return Rendered(_page(title, "".join(body), back_href), thumbnails)


def render_empty(title: str, sentence: str, back_href: str | None = None) -> str:
    return _page(title, f"<p class='missing'>{_esc(sentence)}</p>", back_href)


def _page(title: str, body: str, back_href: str | None) -> str:
    """ページの全体。`back_href` があれば、上と下に研究の画面へ戻るリンクを置く。

    `data-back` は、別窓で開いたときにタブを閉じる印（D30 の仮置き 37。ページの頭の
    スクリプトが見る。読み戻しのページと同じ作り）。
    """
    back = (
        ""
        if back_href is None
        else f"<nav class='back'><a href='{_esc(back_href)}' target='_top' data-back>"
        "← 研究の画面へ戻る</a></nav>"
    )
    return (
        _PAGE.replace("__TITLE__", _esc(title)).replace("__BACK__", back).replace("__BODY__", body)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=Path("."),
        help="`experiment run --out` に渡した置き場（その下の runs/ を読む）",
    )
    parser.add_argument("--experiment", required=True, help="実験の名前")
    parser.add_argument("--version", type=int, required=True, help="実験の版")
    parser.add_argument(
        "--snapshots", type=Path, help="snapshot の置き場（既定: <runs-root>/data/snapshots）"
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        help="カードの置き場（research/hypotheses/）を持つリポジトリ（既定: --runs-root と同じ）",
    )
    parser.add_argument(
        "--out", type=Path, help="出力の HTML（既定: 実験の版のフォルダの charts/index.html）"
    )
    args = parser.parse_args(argv)
    snapshots = args.snapshots or args.runs_root / "data" / "snapshots"
    try:
        result = build(
            args.runs_root,
            args.experiment,
            args.version,
            SnapshotBars(snapshots),
            args.out,
            repo_root=args.repo_root,
        )
    except ChartInputError as exc:
        print(f"図の材料を読めない: {exc}（何も書かない）", file=sys.stderr)
        return EXIT_INPUT
    except Exception as exc:  # noqa: BLE001 - 例外の文に値が入りうるので種類だけを出す
        print(
            f"図を作れない: {type(exc).__name__}（何も書かない。例外の文は出さない）",
            file=sys.stderr,
        )
        return EXIT_INPUT
    stream = sys.stderr if result.code == EXIT_SEALED else sys.stdout
    print(result.message, file=stream)
    return result.code


#: 配色（明るい配色と暗い配色。図のページと縮小の図で同じ値。D30 §5.4 の 10）。
_COLORS = """:root {
  --bg: #f6f7f9; --panel: #ffffff; --text: #1d2330; --muted: #677085; --line: #dfe3ea;
  --code: #f0f2f5; --up: #0b6b3a; --down: #b3140c; --grid: #e8ebf0;
  --stop: #c2410c; --tp: #15803d; --mark: #1d2330; --signal: #b7791f;
  --l0: #8fb3ee; --l1: #bea6f2; --l2: #7fcbc1; --l3: #eba3c9; --l4: #b3b9c6;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #14171d; --panel: #1c2028; --text: #e4e7ee; --muted: #9aa3b5; --line: #2e3442;
    --code: #262b35; --up: #4fd18b; --down: #ff6b5e; --grid: #262b35;
    --stop: #fb923c; --tp: #4ade80; --mark: #e4e7ee; --signal: #f0b860;
    --l0: #5d7fb8; --l1: #8a78bf; --l2: #4a9e95; --l3: #b46a92; --l4: #7d8595;
  }
}
"""

#: 縮小の図（単体の SVG）の文字（図のページでは本文の文字を引き継ぐ）。
_SVG_FONT = """svg.chart {
  font-family: -apple-system, BlinkMacSystemFont, "Hiragino Sans", "Hiragino Kaku Gothic ProN",
    "Noto Sans JP", sans-serif;
}
"""

#: 場面の図（SVG）の見た目。図のページと縮小の図で同じ規則（D30 §5.4 の 10、仮置き 41）。
_SVG_CSS = """svg .sub-label { fill: var(--muted); font-size: 11px; }
svg .plot { fill: var(--panel); }
svg .grid { stroke: var(--grid); stroke-width: 1; }
svg .axis { fill: var(--muted); font-size: 11px; }
/* ローソク足を最も目立たせ、指標の線は薄くする（D30 §5.4 の 10）。 */
svg .candle line { stroke-width: 1.4; stroke-opacity: 1; }
svg .candle rect { stroke-width: 1; stroke-opacity: 1; fill-opacity: 1; }
svg .candle.up line, svg .candle.up rect { stroke: var(--up); fill: var(--up); }
svg .candle.down line, svg .candle.down rect { stroke: var(--down); fill: var(--down); }
svg .gap line { stroke: var(--muted); stroke-dasharray: 3 3; }
svg .gap text { fill: var(--muted); font-size: 11px; }
svg .line { fill: none; stroke-width: 1.1; stroke-opacity: 0.75; }
svg .l0 { stroke: var(--l0); } svg .l1 { stroke: var(--l1); } svg .l2 { stroke: var(--l2); }
svg .l3 { stroke: var(--l3); stroke-dasharray: 5 3; }
svg .l4 { stroke: var(--l4); stroke-dasharray: 2 2; }
svg .level { fill: none; stroke-width: 1.4; stroke-dasharray: 6 3; }
svg .level.stop { stroke: var(--stop); } svg .level.tp { stroke: var(--tp); }
svg .mark line { stroke: var(--mark); stroke-width: 1.6; }
svg .mark text { fill: var(--mark); font-size: 12px; font-weight: 600; }
svg .mark circle { fill: none; stroke: var(--mark); stroke-width: 1.6; }
svg .mark.signal line { stroke: var(--signal); }
svg .mark.signal text { fill: var(--signal); }
svg .arrowhead { fill: var(--mark); } svg .arrowhead.signal { fill: var(--signal); }
"""

#: 図のページだけの見た目。
_PAGE_CSS = """* { box-sizing: border-box; }
html, body { margin: 0; background: var(--bg); color: var(--text); }
body {
  font: 14px/1.6 -apple-system, BlinkMacSystemFont, "Hiragino Sans", "Hiragino Kaku Gothic ProN",
    "Noto Sans JP", sans-serif;
  padding: 20px 16px 48px; max-width: 1180px; margin: 0 auto;
}
h1 { font-size: 19px; margin: 0 0 8px; }
h2 { font-size: 16px; margin: 0 0 4px; }
code { background: var(--code); padding: 1px 4px; border-radius: 4px; font-size: 12.5px; }
.scene { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
  padding: 16px; margin: 16px 0; }
.notes, .missing, .source, .not-drawn-note { color: var(--muted); }
.strategy-rule { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
  padding: 16px; margin: 16px 0; }
.strategy-rule h3 { font-size: 14px; margin: 10px 0 4px; }
table.conditions { border-collapse: collapse; width: 100%; font-size: 13px; }
table.conditions th, table.conditions td { border: 1px solid var(--line); padding: 4px 8px;
  text-align: left; vertical-align: top; }
table.conditions th { background: var(--code); white-space: nowrap; width: 1%; }
table.conditions .alt { color: var(--muted); }
.story { margin: 6px 0 10px; padding-left: 22px; }
.story li { margin: 2px 0; }
details.about { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
  padding: 10px 16px; margin: 16px 0; }
details.about summary { cursor: pointer; font-weight: 600; }
details.about .body { margin-top: 8px; }
.not-drawn h3 { font-size: 14px; margin: 10px 0 4px; }
.chart-wrap { overflow-x: auto; }
svg.chart { width: 100%; min-width: 560px; height: auto; display: block; }
.legend { list-style: none; padding: 0; display: flex; flex-wrap: wrap; gap: 6px 16px;
  font-size: 12.5px; margin: 8px 0; }
.sw { display: inline-block; width: 18px; height: 0; border-top: 2px solid var(--muted);
  vertical-align: middle; margin-right: 6px; }
.sw.candle-sw { height: 10px; width: 8px; border: 1px solid var(--up); background: var(--up); }
.sw.l0 { border-color: var(--l0); } .sw.l1 { border-color: var(--l1); }
.sw.l2 { border-color: var(--l2); }
.sw.l3 { border-color: var(--l3); border-top-style: dashed; }
.sw.l4 { border-color: var(--l4); border-top-style: dotted; }
.sw.stop { border-top: 2px dashed var(--stop); } .sw.tp { border-top: 2px dashed var(--tp); }
.sw.signal { border-color: var(--signal); }
table.kv { border-collapse: collapse; font-size: 13px; margin-top: 8px; }
table.kv th, table.kv td { border: 1px solid var(--line); padding: 4px 9px; text-align: left; }
table.kv th { background: var(--code); white-space: nowrap; }
nav.back { margin: 0 0 12px; font-size: 13px; }
nav.back a { color: var(--muted); }
"""

#: 研究の画面へ戻る（D30 の仮置き 37）: 別窓で開いた（タブの履歴が 1 つ）ときはタブを閉じて元の
#: 研究の画面に戻す。閉じられないとき・同じタブで開いたとき・埋め込みの中では研究の画面へ移る。
#: 読み戻しのページ（`tools.cards.readback`）と同じスクリプト。外部へ通信しない。
_BACK_SCRIPT = """<script>
document.addEventListener("click", (event) => {
  const link = event.target instanceof Element ? event.target.closest("a[data-back]") : null;
  if (!link || window.top !== window.self || window.history.length > 1) return;
  event.preventDefault();
  window.close();
  setTimeout(() => { window.location.href = link.href; }, 200);
});
</script>
"""

_PAGE = (
    """<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>トレードの図 — __TITLE__</title>
<style>
"""
    + _COLORS
    + _PAGE_CSS
    + _SVG_CSS
    + "</style>\n"
    + _BACK_SCRIPT
    + """</head>
<body>
__BACK__
<h1>トレードの図 — __TITLE__</h1>
__BODY__
__BACK__
</body>
</html>
"""
)


if __name__ == "__main__":
    raise SystemExit(main())
