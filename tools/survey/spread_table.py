"""時刻と曜日のマスごとのスプレッドの幅の表を作る道具（D50 第5節。第11節の PR 1）。

設計 D50 v0.5 の決定による。研究期間（2017-01-01〜2023-12-31）の手元の材料だけを読む
（ネットにつながない。追加の取得をしない。戦略の成績は読まない）:

- tick の CSV（USDJPY・EURJPY・EURUSD・GBPJPY）。tick を使うのは、承認済みの tick の CSV 用の
  時刻の表（``tick_time_rule_table_v1.yaml``。一覧は ``approved_time_rule_tables_tick.yaml``）で
  確認済みの週と、候補の規則の間で直し方が同じ週（仮定付き）だけ（第5.2.1節。決定 D50-11 の
  5 回目の答え B）。週の中でも、手元のファイルが覆う期間（ファイルの名前の日本時間の月。P20 (i)）
  の分だけ。覆わない分は列（補正つき）で数える（P19 (a)）。
- MT5 の 1 分足のスプレッドの列（8 通貨。研究ポリシー 第 6 版の標準の組の研究用 snapshot）。
  ポイントを銘柄の価格の刻みで価格の単位に直す（第5.2節の 2）。

段は 2 つ:

- ``survey``: 件数・期間・ハッシュ・欠けの数・マスごとのカレンダーの件数と観測のある取引日の数
  （分け方の候補ごと）・補正の材料の件数・出どころの間の比べの表（一致の割合と残差。値の水準は
  出さない）だけを出す。比べの表は、補正の形・4 通貨のまとめ方・倍率の取引日のまとめ方ごとの
  残差を通貨ごとに並べ、鍵の候補ごとの材料の件数を並べる。人間が決める値（精度の目安 δ・z・p、
  tick の 1 分ごとの代表値、補正の形・まとめ方・鍵、補正の材料が足りるかの線）を受け取らない。
  人間の go（2026-12-19 の答え）があれば、merge 前の道具で走らせてよい（D50 v0.6 第5.5節の注記）。
- ``build``: 人間が決めた値を引数で受け取り、件数の決まり（第5.4節）で分け方を決め、補正を測って
  当て、マスの値（日ごとの平均の平均。決定 D50-4 (a)）を表の版の置き場
  （``--tables-root`` の下の ``<表の版の識別子>/``。``table.csv`` は版管理の外、``manifest.json`` は
  値を含まず版管理で追う。形は ``odyssey_fx.marketdata.domain.spread_table``。D50 の実装 PR 2）に
  だけ書く（P8・P9）。標準出力と記録（manifest）には値を書かない。どの値にも既定値を置かない。

マス（第4.2節。P1・P2）: ニューヨークの現地時刻の 15 分の区分 × 取引日（NY 17:00 から次の 17:00）を
始まりの曜日で分けた種類（3 つ: 週の最初・週の中・週の最後。細かくすると 5 つ）。期間は全期間 1 つか
年ごと（P3）。

欠けの扱い（第5.3節。P6）: 1 分足の記録の無い分・列が負の分・tick を使う分で tick の無い分は観測に
入れない。列が 0 の分は入れる。値を作らない・埋めない。

2024 年以降を開かない仕組み（ADR-0037・ADR-0046）: tick の CSV は名前が 2017-01〜2023-12 の
ものだけを選び、行の時刻が 2024-01-01 00:00 以降なら止める（``tick_time_table`` と同じ守り）。
1 分足は研究履歴の、終わりが 2024-01-01T00:00Z 以前の partition でなければ開く前に止め、
読む行も研究期間に絞る。渡された足に 2024 年以降の時刻があれば止める。

何で作ったかの記録（D50 第6.3.1節の v0.15 の注記）: 表の版の識別の材料に、道具のファイルと、値を
決める共通のコード 7 ファイル（``SHARED_CODE``）のハッシュを入れる。封印の取り込みが、比べ済みの
一覧と照らす。照らさない手がかりとして、作ったコミットと依存を固定するファイルのハッシュを、
識別の材料の外の欄 ``built_from`` に書く。

実行（作業木の根で。``build`` の値は版管理の外へ。人間の go の後だけ。第5.5節）::

    nice -n 10 uv run --frozen python -m tools.survey.spread_table survey \\
        --csv-root <tick の CSV の根> --snapshots <snapshot の根> --out-dir <作業の場所>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, Final
from zoneinfo import ZoneInfo

import polars as pl

from odyssey_fx.app.config import calendars as calendars_code
from odyssey_fx.app.config import symbols as symbols_code
from odyssey_fx.app.config import time_rules as time_rules_code
from odyssey_fx.app.config.calendars import load_calendar
from odyssey_fx.app.config.symbols import load_symbol_spec
from odyssey_fx.app.config.time_rules import load_time_rule_table
from odyssey_fx.common import trading_slot as trading_slot_code
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.common.trading_slot import trading_slot_of
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.quality_access_log import require_partition_read_allowed
from odyssey_fx.marketdata.domain import calendar as calendar_code
from odyssey_fx.marketdata.domain import spread_table as sp
from odyssey_fx.marketdata.domain import time_rule as time_rule_code
from odyssey_fx.marketdata.domain.calendar import TradingCalendar
from odyssey_fx.marketdata.domain.series import PriceBasis
from odyssey_fx.marketdata.domain.snapshot import PartitionRecord, SnapshotManifest
from odyssey_fx.marketdata.domain.time_rule import TimeRuleMark, TimeRuleTable
from tools.survey import tick_time_table as tt

__all__ = [
    "BuildParams",
    "CORRECTION_KEYS",
    "CORRECTION_POOLINGS",
    "CellCounts",
    "Fit",
    "RATIO_AGGREGATIONS",
    "SHARED_CODE",
    "InsufficientMaterial",
    "Material",
    "OutsideWeekRecord",
    "ScanRefused",
    "Slot",
    "TickProblem",
    "build",
    "built_from",
    "calendar_slots",
    "choose_partition",
    "code_hashes",
    "collect",
    "comparison_table",
    "correction",
    "covered_sundays",
    "file_sundays",
    "main",
    "open_sessions",
    "partition_counts",
    "required_count",
    "slot_of",
    "survey",
    "tick_minutes",
    "tick_weeks",
    "with_slots",
]

#: 幅の表を作る 8 通貨（D50 第5.1節）。
PAIRS: Final[tuple[str, ...]] = (
    "USDJPY",
    "EURJPY",
    "GBPJPY",
    "AUDJPY",
    "EURUSD",
    "GBPUSD",
    "AUDUSD",
    "USDCHF",
)
#: tick の CSV のある 4 通貨（tick の CSV 用の時刻の表が覆う通貨）。
TICK_PAIRS: Final[tuple[str, ...]] = tt.PAIRS
#: 1 分足（スプレッドの列）: 研究ポリシー 第 6 版の比較の前提の標準の組
#: （``research_policy_v6.yaml``）。
MT5_SNAPSHOTS: Final[Mapping[str, str]] = {
    "USDJPY": "ecaaf53fcdedbc1977184b390c36e2714c658829341eed3ec5d71588d3bfc622",
    "EURJPY": "db6cf465bcfd40ff250bdd70c254fbde3dd3c1c42d538f4b731456f21fc0380d",
    "GBPJPY": "455d1d38f924f2711aea51eebea7d5d8d24708505e64c7085c7b099333fa5188",
    "AUDJPY": "dc411b9ec1054b073d0c610d74bad27a6801d85c9b46f76ff0a0ac705dc36843",
    "EURUSD": "4e6eb8d40df023685b6b0739bd202d132c97997de68e8d55f0b4114c89bb917b",
    "GBPUSD": "b9ca3a2142bf7c498c5b0b1fb803c0c44df6938dad76a11bd6203e9667437f6e",
    "AUDUSD": "07362e2223e99b24030b61433c0cc6a78c1a34cbbe9708e1cc04adb744bfe75d",
    "USDCHF": "1139abd01c3d1f1d4c564e5f123e4a979b42b8ed8ae1fc8b15b0d27752472298",
}
TICK_TABLE: Final = Path("docs/design/time_rules/tick_time_rule_table_v1.yaml")
TICK_APPROVED: Final = Path("docs/design/time_rules/approved_time_rule_tables_tick.yaml")
#: 取引カレンダー（研究ポリシー 第 6 版の前提のファイル）。
CALENDAR: Final = Path("configs/calendars/fx_ny17_oanda_v1.yaml")
SYMBOLS: Final = Path("configs/symbols")

#: 研究期間（UTC の秒の半開区間。D50 第5.4節の段 3）。2016 年と 2024 年以降は使わない。
RESEARCH_START: Final = int(datetime(2017, 1, 1, tzinfo=UTC).timestamp())
RESEARCH_END: Final = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp())

NEW_YORK: Final = ZoneInfo("America/New_York")
#: 取引日の境界（取引カレンダーの週の開閉の現地時刻。第4.2節）。
BOUNDARY: Final = time(17, 0)
SLOT_SECONDS: Final = 15 * 60
SLOTS_PER_DAY: Final = 96

#: 曜日の種類（取引日の始まりの曜日。Python の weekday: 月 0 … 日 6）。
#: P2 の 3 つと、件数の決まりで細かくした 5 つ。
KIND_SETS: Final[Mapping[str, Mapping[int, str]]] = {
    "3": {6: "first", 0: "middle", 1: "middle", 2: "middle", 3: "last"},
    "5": {6: "sun", 0: "mon", 1: "tue", 2: "wed", 3: "thu"},
}
KIND_NAMES: Final[Mapping[str, str]] = {
    "first": "週の最初の取引日",
    "middle": "週の中の取引日",
    "last": "週の最後の取引日",
    "sun": "日曜に始まる取引日",
    "mon": "月曜に始まる取引日",
    "tue": "火曜に始まる取引日",
    "wed": "水曜に始まる取引日",
    "thu": "木曜に始まる取引日",
}
PERIOD_SPLITS: Final[tuple[str, ...]] = ("all", "year")
#: 分け方の候補（期間の分け方, 曜日の種類）。最も粗いものが先頭。
CANDIDATES: Final[tuple[tuple[str, str], ...]] = (
    ("all", "3"),
    ("year", "3"),
    ("all", "5"),
    ("year", "5"),
)
#: tick の 1 分ごとの代表値の候補（D12 §11.6.3 の手順 1。第5.2節の 1）。
REPRESENTATIVES: Final[tuple[str, ...]] = ("first", "last", "min", "max", "mean")
#: 補正の形の候補（第5.2節の 3。倍率か差か × 全体で 1 つかマスごとか）。
CORRECTION_FORMS: Final[tuple[str, ...]] = (
    "diff_global",
    "ratio_global",
    "diff_cell",
    "ratio_cell",
)
#: tick を使う週の印（確認済みと、候補の間で直し方が同じ仮定付き。第5.2.1節）。
TICK_USABLE: Final = frozenset({TimeRuleMark.CONFIRMED, TimeRuleMark.ASSUMED_SAME})
#: 1 pip あたりのポイントの数（8 通貨とも。補正を通貨の間でまとめる前提。仮置き 6）。
POINTS_PER_PIP: Final = 10
#: 表の値の桁（価格の刻みより 4 桁細かく、偶数丸め）。
VALUE_EXTRA_DIGITS: Final = 4
#: 記録の形の版。
FORMAT_VERSION: Final = 1
#: 表の版の置き場に書く補正の値のファイル（版管理の外。値を含む。決定 P9）。
CORRECTION_FILE: Final = "correction.json"
#: 値を決める共通のコード（この道具のほか、ほかの機能も使うファイル。リポジトリの根からのパス →
#: モジュール）。D50 第0.3節の「表の記録に共通のコードを残すか」の答え = A。ハッシュを表の版の識別の
#: 材料に残す。ここに無いコード（1 分足の読み方・時刻の型・外部の部品）の変更は見張らない。
SHARED_CODE: Final[Mapping[str, ModuleType]] = MappingProxyType(
    {
        # tick のファイルの選び方と、ファイルが覆う期間。
        "tools/survey/tick_time_table.py": tt,
        # 時刻の規則の表と、その読み方。
        "src/odyssey_fx/marketdata/domain/time_rule.py": time_rule_code,
        "src/odyssey_fx/app/config/time_rules.py": time_rules_code,
        # カレンダーの設定の読み方と、開場の時間。
        "src/odyssey_fx/app/config/calendars.py": calendars_code,
        "src/odyssey_fx/marketdata/domain/calendar.py": calendar_code,
        # 銘柄の価格の刻みの読み方。
        "src/odyssey_fx/app/config/symbols.py": symbols_code,
        # 時刻からマスを決める関数。
        "src/odyssey_fx/common/trading_slot.py": trading_slot_code,
    }
)
#: 依存を固定するファイル（リポジトリの根から）。
LOCK_FILE: Final = "uv.lock"

ScanRefused = tt.ScanRefused


class OutsideWeekRecord(ScanRefused):
    """1 分足の記録かカレンダーの開場が、どの曜日の種類にも入らない（金曜 17 時〜日曜 17 時）。"""


class TickProblem(ScanRefused):
    """tick の行の買値か売値が空、または買値が売値より小さい（数だけを出す）。"""


class InsufficientMaterial(RuntimeError):
    """件数の決まり（第5.4節）か補正の材料の線を満たさない。表を作らずに止める。"""


# --- マス（第4.2節） -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class Slot:
    """1 分が入るマスの場所: 取引日の始まりのニューヨークの日付と、取引日の中の 15 分の番号。"""

    start_date: date
    slot: int

    @property
    def start_weekday(self) -> int:
        return self.start_date.weekday()

    @property
    def label(self) -> date:
        """取引日の名前（終わりのニューヨークの日付。カレンダーの取引日単位の休場と同じ読み）。"""
        return self.start_date + timedelta(days=1)

    @property
    def week_sunday(self) -> date:
        """その取引日が入る取引の週の日曜（tick の CSV 用の時刻の表の期間の区切り）。"""
        return self.start_date - timedelta(days=(self.start_date.weekday() + 1) % 7)


def slot_of(utc_seconds: int) -> Slot:
    """UTC の時刻（秒）のマスの場所。取引日は NY 17:00 から次の 17:00（壁時計で数える）。

    マスの計算は `common` の関数（`odyssey_fx.common.trading_slot.trading_slot_of`）に寄せた。
    エンジン（D50 の実装 PR 3）と同じ関数で引くので、表を作る道具とエンジンでマスの引き方が同じに
    なる（第9.3節。PR 1 の確認ページの 2 回目の答え 9 = C の完了の条件）。
    """
    common = trading_slot_of(_utc(utc_seconds))
    return Slot(common.start_date, common.slot)


def with_slots(frame: pl.DataFrame, column: str = "minute") -> pl.DataFrame:
    """``slot_of`` と同じマスを列に足す（``start_date``・``slot``・``start_wd`` を足す）。

    マスの計算は ``slot_of``（`common` の関数）だけで行い、道具にマスの計算を残さない（D50 の実装
    PR 3 の確認ページの軽い確認 問い 7）。同じ UTC の 15 分の区切りの分は同じマスに入るので
    （第4.2節【導出】）、区切りごとに 1 回だけ引いて列に戻す。
    """
    blocks = frame.select((pl.col(column) // SLOT_SECONDS).alias("_block")).unique()
    rows = []
    for block in blocks.get_column("_block").to_list():
        s = slot_of(int(block) * SLOT_SECONDS)
        rows.append((block, s.start_date, s.slot, s.start_weekday))
    lookup = pl.DataFrame(
        rows,
        schema={
            "_block": blocks.schema["_block"],
            "start_date": pl.Date,
            "slot": pl.Int32,
            "start_wd": pl.Int32,
        },
        orient="row",
    )
    return (
        frame.with_columns((pl.col(column) // SLOT_SECONDS).alias("_block"))
        .join(lookup, on="_block", how="left", maintain_order="left")
        .drop("_block")
    )


def kind_of(kind_set: str, start_weekday: int) -> str | None:
    return KIND_SETS[kind_set].get(start_weekday)


def period_of(split: str, s: Slot) -> str:
    """期間の名前。年ごとは取引日の名前（終わりの日付）の年。"""
    return "all" if split == "all" else str(s.label.year)


def _utc(seconds: int) -> UtcTime:
    return UtcTime(datetime.fromtimestamp(seconds, UTC))


def calendar_slots(
    calendar: TradingCalendar, start: int = RESEARCH_START, end: int = RESEARCH_END
) -> set[Slot]:
    """カレンダーで開場している分を 1 つ以上含むマスの場所（第5.4節の 3 (i)。値を読まない）。"""
    if calendar.trading_day_boundary != BOUNDARY:
        raise ScanRefused(
            f"カレンダー {calendar.id} 版 {calendar.version} の取引日の境界が"
            f" {calendar.trading_day_boundary} で、17:00 でない"
        )
    out: set[Slot] = set()
    outside = 0
    for part in calendar.sessions(Interval(start=_utc(start), end=_utc(end))):
        t = int(part.start.value.timestamp())
        stop = int(part.end.value.timestamp())
        while t < stop:
            s = slot_of(t)
            if kind_of("3", s.start_weekday) is None:
                outside += 1
            else:
                out.add(s)
            t = (t // SLOT_SECONDS + 1) * SLOT_SECONDS
    if outside:
        raise OutsideWeekRecord(
            f"カレンダーの開場が、どの曜日の種類にも入らない 15 分に {outside} 個ある（金曜 17 時〜"
            "日曜 17 時に始まる取引日）。マスの定義（D50 第4.2節）の外なので止めた"
        )
    return out


# --- tick の CSV（第5.2節の 1） -------------------------------------------------------------


def tick_weeks(
    table: TimeRuleTable, pair: str, sundays: Iterable[date]
) -> dict[date, TimeRuleMark]:
    """週（日曜）ごとの tick の CSV 用の時刻の表の印。表が覆わない週は入れない。"""
    out: dict[date, TimeRuleMark] = {}
    for sunday in sundays:
        row = table.row_for(pair, sunday)
        if row is not None:
            out[sunday] = row.mark
    return out


def covered_sundays(coverage: Iterable[tuple[int, int]]) -> list[date]:
    """覆う期間（UTC の秒の半開区間）が、取引の週の中（日曜 17 時〜金曜 17 時）にかかる週の日曜。"""
    days: set[date] = set()
    for lo, hi in coverage:
        t = lo // SLOT_SECONDS * SLOT_SECONDS
        while t < hi:
            s = slot_of(t)
            if kind_of("3", s.start_weekday) is not None:
                days.add(s.week_sunday)
            t += SLOT_SECONDS
    return sorted(days)


def file_sundays(files: Sequence[tt.TickFile]) -> list[date]:
    """手元のファイルが覆う期間（日本時間の月。P20 (i)）にかかる週の日曜。"""
    return covered_sundays(
        (int(f.start_utc.timestamp()), int(f.end_utc.timestamp())) for f in files
    )


@dataclass(slots=True)
class _TickMinute:
    first: Fraction
    last: Fraction
    low: Fraction
    high: Fraction
    total: Fraction
    count: int
    first_ms: int
    last_ms: int

    def rep(self, name: str) -> Fraction:
        if name == "first":
            return self.first
        if name == "last":
            return self.last
        if name == "min":
            return self.low
        if name == "max":
            return self.high
        if name == "mean":
            return self.total / self.count
        raise ValueError(f"代表値の名前が違う: {name!r}")


def _parse_raw_ms(day: str, clock: str) -> int:
    if len(day) != 10 or day[4] != "." or day[7] != ".":
        raise ValueError(f"tick の日付の書式が違う: {day!r}")
    if len(clock) != 12 or clock[2] != ":" or clock[5] != ":" or clock[8] != ".":
        raise ValueError(f"tick の時刻の書式が違う: {clock!r}")
    base = int(datetime(int(day[0:4]), int(day[5:7]), int(day[8:10]), tzinfo=UTC).timestamp())
    return (
        base * 1000
        + int(clock[0:2]) * 3_600_000
        + int(clock[3:5]) * 60_000
        + int(clock[6:8]) * 1000
        + int(clock[9:12])
    )


def read_ticks(path: Path, sha: Any) -> Iterator[tuple[int, str, str]]:
    """tick の CSV の行を（生の時刻のミリ秒, 売値, 買値）で返す。

    ``sha`` に読んだバイト列をすべて入れる。2024-01-01 00:00 以降の時刻の行が出たら止める。
    列の数が足りない行は飛ばす（前例 ``tick_time_table.read_raw_ticks`` と同じ）。
    """
    with path.open("rb") as f:
        header = f.readline()
        sha.update(header)
        for line in f:
            sha.update(line)
            cols = line.decode("utf-8").rstrip("\r\n").split("\t")
            if len(cols) < 4:
                continue
            raw = _parse_raw_ms(cols[0], cols[1])
            if raw >= tt.RAW_LIMIT_MS:
                raise tt.RawTimeOutOfRange(
                    f"{path.name}: 2024-01-01 00:00 以降の時刻の行がある。"
                    "読むのを止めた（ADR-0037）"
                )
            yield raw, cols[2], cols[3]


@dataclass(slots=True)
class TickRead:
    """1 通貨の tick の読み（分ごとの幅の集計と、件数とハッシュ）。値は外に書かない。"""

    minutes: dict[int, _TickMinute] = field(default_factory=dict)
    files: list[dict[str, str]] = field(default_factory=list)
    coverage: list[tuple[int, int]] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)
    ticks_used: int = 0
    ticks_other_weeks: int = 0
    ticks_outside_research: int = 0
    ticks_outside_coverage: int = 0


def tick_minutes(csv_root: Path, pair: str, table: TimeRuleTable, point: Decimal) -> TickRead:
    """tick を使う週の tick を UTC の 1 分ごとの幅（ポイント）に集計する（第5.2節の 1）。

    週の印は tick の CSV 用の時刻の表で、tick の生の時刻の暦日で行を引き、その行の変換で UTC に
    直す。確認済みと、候補の間で直し方が同じ仮定付きの行の tick だけを使う。
    """
    files, skipped = tt.tick_files(csv_root, pair)
    out = TickRead(skipped_files=skipped)
    point_f = Fraction(point)
    coverage_start = table.coverage_start
    for tf in files:
        start = int(tf.start_utc.timestamp())
        end = int(tf.end_utc.timestamp())
        out.coverage.append((start, end))
        sha = hashlib.sha256()
        empty = 0
        inverted = 0
        for raw, bid, ask in read_ticks(tf.path, sha):
            raw_day = datetime.fromtimestamp(raw // 1000, UTC).date()
            row = table.row_for(pair, raw_day)
            if row is None:
                if raw_day < coverage_start:
                    out.ticks_outside_research += 1
                    continue
                raise ScanRefused(f"{pair} {raw_day} の tick が tick の CSV 用の時刻の表の行に無い")
            if row.mark not in TICK_USABLE:
                out.ticks_other_weeks += 1
                continue
            if bid == "" or ask == "":
                empty += 1
                continue
            width = (Fraction(ask) - Fraction(bid)) / point_f
            if width < 0:
                inverted += 1
                continue
            utc_ms = raw - row.standard_offset_hours * 3_600_000
            minute = utc_ms // 60_000 * 60
            if not RESEARCH_START <= minute < RESEARCH_END:
                out.ticks_outside_research += 1
                continue
            if not start <= minute < end:
                out.ticks_outside_coverage += 1
            out.ticks_used += 1
            cur = out.minutes.get(minute)
            if cur is None:
                out.minutes[minute] = _TickMinute(
                    width, width, width, width, width, 1, utc_ms, utc_ms
                )
                continue
            if utc_ms < cur.first_ms:
                cur.first, cur.first_ms = width, utc_ms
            if utc_ms >= cur.last_ms:
                cur.last, cur.last_ms = width, utc_ms
            cur.low = min(cur.low, width)
            cur.high = max(cur.high, width)
            cur.total += width
            cur.count += 1
        if empty or inverted:
            raise TickProblem(
                f"{tf.path.name}: 買値か売値の欄が空の行が {empty} 個、買値が売値より小さい行が"
                f" {inverted} 個ある。扱いが設計に無いので止めた（値は出さない）"
            )
        out.files.append({"file": f"{pair}/{tf.path.name}", "sha256": sha.hexdigest()})
    return out


# --- 系列と集計（第5.2節〜第5.3節） -------------------------------------------------------


@dataclass(slots=True)
class DaySlot:
    """1 通貨・1 取引日・1 マスの集計（分の数と幅の和。幅はポイント）。"""

    records: int = 0
    n_col: int = 0
    sum_col: int = 0
    n_tick: int = 0
    sum_rep: dict[str, Fraction] = field(default_factory=dict)

    @property
    def observed(self) -> bool:
        return self.n_col + self.n_tick > 0


@dataclass(frozen=True, slots=True)
class Overlap:
    """補正を測る 1 分（tick を使う分で、同じ分の列も使える分）。幅はポイント。"""

    pair: str
    slot: Slot
    column: int
    reps: tuple[Fraction, ...]


@dataclass(slots=True)
class Material:
    """1 通貨の系列の集計と件数（値は外に書かない）。"""

    pair: str
    point: Decimal
    days: dict[Slot, DaySlot] = field(default_factory=dict)
    overlaps: list[Overlap] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    weeks: dict[str, int] = field(default_factory=dict)
    tick: TickRead | None = None
    #: 分ごとの系列（第5.2節の 4。値を含む。版管理の外にだけ書く）。
    series: pl.DataFrame | None = None


BarReader = Callable[[str], pl.DataFrame]


def collect(
    pair: str,
    bars: pl.DataFrame,
    point: Decimal,
    tick: TickRead | None,
    week_marks: Mapping[date, TimeRuleMark],
    *,
    sessions: Sequence[tuple[int, int]],
) -> Material:
    """1 通貨の 1 分足を、マスと材料に分けて集計する。

    1 分足は列 ``minute``（UTC の秒）と ``spread``（ポイント）を持つ。``sessions`` はカレンダーで
    開場している区間（UTC の秒の半開区間。``open_sessions``）。休場の分の記録は、記録のある
    マスとして数えるが、どのマスの観測にもならない（第4.2節）。

    分ごとの材料（第5.3節）: tick を使う週で手元のファイルが覆う分は tick（tick が無ければ観測に
    入れない）、それ以外は列（負なら入れない。0 は入れる）。1 分足の記録の無い分は観測に入れない。
    """
    if bars.height and bars["spread"].null_count():
        raise ScanRefused(f"{pair} の 1 分足に列 spread の値が無い行がある")
    late = bars.filter(pl.col("minute") >= RESEARCH_END).height
    if late:
        raise ScanRefused(
            f"{pair} の 1 分足に 2024-01-01 以降の足が {late} 本ある。読むのを止めた（ADR-0037）"
        )
    frame = with_slots(bars.filter(pl.col("minute") >= RESEARCH_START))
    outside = frame.filter(~pl.col("start_wd").is_in(list(KIND_SETS["3"]))).height
    if outside:
        raise OutsideWeekRecord(
            f"{pair} の 1 分足の {outside} 本が、どの曜日の種類にも入らない（金曜 17 時〜"
            "日曜 17 時に始まる取引日）。マスの定義（D50 第4.2節）の外なので止めた"
        )
    usable = sorted(d for d, m in week_marks.items() if m in TICK_USABLE)
    coverage = tick.coverage if tick is not None else []
    covered: pl.Expr = pl.lit(False)
    for lo, hi in coverage:
        covered = covered | ((pl.col("minute") >= lo) & (pl.col("minute") < hi))
    # tick を使う週の取引日（日曜〜木曜に始まる取引日）の始まりの日付。
    region_dates = sorted({d + timedelta(days=k) for d in usable for k in range(5)})
    frame = frame.with_columns(
        region=pl.col("start_date").is_in(region_dates) & covered
        if region_dates and coverage
        else pl.lit(False)
    )
    frame = frame.with_columns(open=_open_expr(frame["minute"], sessions))
    mat = Material(pair=pair, point=point, tick=tick)
    days = mat.days
    for start_date, slot, n in frame.group_by("start_date", "slot").agg(pl.len()).iter_rows():
        days.setdefault(Slot(start_date, slot), DaySlot()).records += n
    closed = frame.filter(~pl.col("open"))
    frame_open = frame.filter(pl.col("open"))
    column = frame_open.filter(~pl.col("region"))
    negative = column.filter(pl.col("spread") < 0).height
    good = column.filter(pl.col("spread") >= 0)
    for start_date, slot, n, total in (
        good.group_by("start_date", "slot").agg(pl.len(), pl.col("spread").sum()).iter_rows()
    ):
        cell = days[Slot(start_date, slot)]
        cell.n_col += n
        cell.sum_col += int(total)
    no_tick = 0
    tick_minutes_used = 0
    region = frame_open.filter(pl.col("region")).select("minute", "spread")
    minutes = tick.minutes if tick is not None else {}
    region_rows: list[dict[str, Any]] = []
    for minute, spread in region.iter_rows():
        row: dict[str, Any] = {
            "minute": minute,
            "column_points": spread,
            "material": "none",
            "missing": "",
        }
        region_rows.append(row)
        if spread < 0:
            # 列が負の分は、tick の分でも観測に入れない（第5.3節の表の行をすべての分に当てる）。
            negative += 1
            row["missing"] = "negative_column"
            continue
        found = minutes.get(minute)
        if found is None:
            no_tick += 1
            row["missing"] = "no_tick"
            continue
        tick_minutes_used += 1
        s = slot_of(minute)
        cell = days[s]
        reps = tuple(found.rep(r) for r in REPRESENTATIVES)
        row["material"] = "tick"
        for name, value in zip(REPRESENTATIVES, reps, strict=True):
            row[f"tick_{name}"] = _fraction_text(value)
        cell.n_tick += 1
        for name, value in zip(REPRESENTATIVES, reps, strict=True):
            cell.sum_rep[name] = cell.sum_rep.get(name, Fraction(0)) + value
        mat.overlaps.append(Overlap(pair, s, int(spread), reps))
    mat.counts = {
        "records": frame.height,
        "before_research_not_used": bars.height - frame.height,
        "missing_calendar_closed": closed.height,
        "column_minutes": good.height,
        "tick_minutes": tick_minutes_used,
        "missing_negative_column": negative,
        "missing_no_tick": no_tick,
        "overlap_minutes": len(mat.overlaps),
        "observed_day_slots": sum(1 for d in days.values() if d.observed),
    }
    mat.weeks = _week_counts(frame_open, week_marks, coverage)
    mat.series = _series(pair, column, region_rows, closed)
    return mat


SERIES_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "pair": pl.String,
    "minute": pl.Int64,
    "material": pl.String,
    "missing": pl.String,
    "column_points": pl.Int64,
    **{f"tick_{name}": pl.String for name in REPRESENTATIVES},
}


def _series(
    pair: str, column: pl.DataFrame, region_rows: list[dict[str, Any]], closed: pl.DataFrame
) -> pl.DataFrame:
    """分ごとの系列 ``(通貨, UTC の分, 幅, 材料, 欠けの印)`` の行（第5.2節の 4）。

    幅は列のポイント（補正の前）と、tick の分の 5 つの代表値（ポイントの分数の文字列）。
    補正は値のファイルに書く。材料は ``column``・``tick``・``none``（観測に入れない分）。
    休場の分の記録は欠けの印 ``calendar_closed``。
    """
    col = column.select(
        pl.lit(pair).alias("pair"),
        pl.col("minute"),
        pl.when(pl.col("spread") >= 0)
        .then(pl.lit("column"))
        .otherwise(pl.lit("none"))
        .alias("material"),
        pl.when(pl.col("spread") >= 0)
        .then(pl.lit(""))
        .otherwise(pl.lit("negative_column"))
        .alias("missing"),
        pl.col("spread").alias("column_points"),
        *[pl.lit(None, dtype=pl.String).alias(f"tick_{name}") for name in REPRESENTATIVES],
    )
    reg = pl.DataFrame(
        [{"pair": pair, **r} for r in region_rows], schema=dict(SERIES_SCHEMA), orient="row"
    )
    shut = closed.select(
        pl.lit(pair).alias("pair"),
        pl.col("minute"),
        pl.lit("none").alias("material"),
        pl.lit("calendar_closed").alias("missing"),
        pl.col("spread").alias("column_points"),
        *[pl.lit(None, dtype=pl.String).alias(f"tick_{name}") for name in REPRESENTATIVES],
    )
    schema = pl.Schema(SERIES_SCHEMA)
    return pl.concat([col.cast(schema), reg, shut.cast(schema)]).sort("minute")


def open_sessions(
    calendar: TradingCalendar, start: int = RESEARCH_START, end: int = RESEARCH_END
) -> list[tuple[int, int]]:
    """カレンダーで開場している区間（UTC の秒の半開区間。昇順で重ならない）。"""
    return [
        (int(part.start.value.timestamp()), int(part.end.value.timestamp()))
        for part in calendar.sessions(Interval(start=_utc(start), end=_utc(end)))
    ]


def _open_expr(minutes: pl.Series, sessions: Sequence[tuple[int, int]]) -> pl.Series:
    """各分の始まりが、開場の区間のどれかに入るか。"""
    if not sessions:
        return pl.Series([False] * len(minutes), dtype=pl.Boolean)
    starts = pl.Series([a for a, _b in sessions], dtype=pl.Int64)
    ends = pl.Series([b for _a, b in sessions], dtype=pl.Int64)
    idx = starts.search_sorted(minutes, side="right").cast(pl.Int64) - 1
    safe = idx.clip(lower_bound=0)
    return (idx >= 0) & (minutes < ends.gather(safe))


def _week_counts(
    frame: pl.DataFrame,
    week_marks: Mapping[date, TimeRuleMark],
    coverage: Sequence[tuple[int, int]],
) -> dict[str, int]:
    """tick を使った週（確認済み・直し方が同じの別）と、tick があっても列で代えた週の数。

    第5.2.1節の「tick を使う週」の (5)。
    """
    if not coverage:
        return {}
    used = {
        Slot(d, 0).week_sunday
        for d in frame.filter(pl.col("region"))["start_date"].unique().to_list()
    }
    covered_weeks = covered_sundays(coverage)
    return {
        "tick_weeks_confirmed": sum(1 for d in used if week_marks.get(d) is TimeRuleMark.CONFIRMED),
        "tick_weeks_assumed_same": sum(
            1 for d in used if week_marks.get(d) is TimeRuleMark.ASSUMED_SAME
        ),
        "weeks_with_ticks_but_column": sum(
            1 for d in covered_weeks if d in week_marks and week_marks[d] not in TICK_USABLE
        ),
    }


# --- 件数の決まり（第5.4節） ---------------------------------------------------------------


def required_count(delta: Fraction, z: Fraction, p: Fraction) -> int:
    """必要な件数 ``N = z² × p(1 − p) ÷ δ²``（切り上げ）。値はすべて人間が決めて渡す。"""
    if not (delta > 0 and z > 0 and 0 < p < 1):
        raise ValueError("δ・z は正、p は 0 と 1 の間")
    return math.ceil(z * z * p * (1 - p) / (delta * delta))


@dataclass(frozen=True, slots=True)
class CellCounts:
    """マスの件数: カレンダーの件数 (i)、観測のある取引日の数 (ii)、記録のある分があるか。"""

    calendar_days: int
    observed_days: int
    has_record: bool

    @property
    def required(self) -> bool:
        """値を持たなければならないマスか（開場の分か記録のある分を含む。第4.2節）。"""
        return self.calendar_days > 0 or self.has_record


Cell = tuple[str, str, int]  # (期間, 曜日の種類, 15 分の番号)


def cell_key(split: str, kind_set: str, s: Slot) -> Cell:
    kind = kind_of(kind_set, s.start_weekday)
    if kind is None:  # pragma: no cover - collect と calendar_slots が先に止める
        raise OutsideWeekRecord(f"{s} はどの曜日の種類にも入らない")
    return (period_of(split, s), kind, s.slot)


def partition_counts(
    days: Mapping[Slot, DaySlot], cal: Iterable[Slot], split: str, kind_set: str
) -> dict[Cell, CellCounts]:
    """分け方 1 つのマスごとの件数（値を見ない。使える分があるかだけを数える）。"""
    cal_days: dict[Cell, set[date]] = defaultdict(set)
    obs_days: dict[Cell, set[date]] = defaultdict(set)
    records: set[Cell] = set()
    for s in cal:
        cal_days[cell_key(split, kind_set, s)].add(s.start_date)
    for s, d in days.items():
        key = cell_key(split, kind_set, s)
        if d.records:
            records.add(key)
        if d.observed:
            obs_days[key].add(s.start_date)
    keys = set(cal_days) | records | set(obs_days)
    return {
        k: CellCounts(len(cal_days.get(k, ())), len(obs_days.get(k, ())), k in records)
        for k in sorted(keys)
    }


def _min_observed(counts: Mapping[Cell, CellCounts]) -> int:
    values = [c.observed_days for c in counts.values() if c.required]
    return min(values) if values else 0


def choose_partition(
    by_candidate: Mapping[tuple[str, str], Mapping[Cell, CellCounts]], n: int
) -> tuple[str, str]:
    """件数の決まりで分け方を決める（第5.4節の 4）。

    全期間 1 つ × 曜日の種類 3 つで、値を持たなければならないすべてのマスの観測のある取引日が
    ``n`` 以上でなければ止める。満たせば、年ごとに分けても満たすなら年ごとにし（期間の分け方を
    先に決める）、その期間の分け方で曜日の種類を 5 つにしても満たすなら 5 つにする。
    """
    base = by_candidate[("all", "3")]
    short = sum(1 for c in base.values() if c.required and c.observed_days < n)
    if short or not any(c.required for c in base.values()):
        raise InsufficientMaterial(
            f"最も粗い分け方（全期間 1 つ × 曜日の種類 3 つ）でも、観測のある取引日が N={n} に"
            f"足りないマスが {short} 個ある。表を作らずに止めた（D50 第5.4節の 4。人間に問う）"
        )
    split = "year" if _min_observed(by_candidate[("year", "3")]) >= n else "all"
    kinds = "5" if _min_observed(by_candidate[(split, "5")]) >= n else "3"
    return split, kinds


# --- 補正（第5.2節の 3） --------------------------------------------------------------------

#: 補正の鍵の候補（マスごとの形のときだけ効く。2026-12-19 の答え: 仮置き 19 は 2 回目で決める）。
#: ``kind_slot`` = 曜日の種類 × 15 分、``period_kind_slot`` = 年 × 曜日の種類 × 15 分、
#: ``slot`` = 15 分だけ。通貨を分けた鍵は、まとめ方 ``per_pair`` で表す。
CORRECTION_KEYS: Final[tuple[str, ...]] = ("kind_slot", "period_kind_slot", "slot")
#: 補正の 4 通貨のまとめ方（2026-12-19 の答え: 仮置き 6 は 2 回目で決める）。
#: ``pooled`` = 4 通貨の取引日をまとめて 1 つ、``per_pair`` = tick のある通貨は自分の通貨で測り
#: ほかの 4 通貨はまとめた値、``equal_weight`` = 通貨ごとに測ってから同じ重みで平均する。
CORRECTION_POOLINGS: Final[tuple[str, ...]] = ("pooled", "per_pair", "equal_weight")
#: 倍率の形の取引日のまとめ方（2026-12-19 の答え: 仮置き 7 = B の後に残る点。2 回目で決める）。
#: ``day_ratio_mean`` = 日ごとの比の平均、``day_mean_ratio`` = 日ごとの平均の比。
RATIO_AGGREGATIONS: Final[tuple[str, ...]] = ("day_ratio_mean", "day_mean_ratio")

CorrKey = tuple[str | int, ...] | None


def corr_key(form: str, kind_set: str, s: Slot, key: str = "kind_slot") -> CorrKey:
    """補正の鍵。全体の形は 1 つ（``None``）。マスごとの形は ``key`` の区切り。"""
    if form.endswith("_global"):
        return None
    if key == "slot":
        return (s.slot,)
    kind = kind_of(kind_set, s.start_weekday)
    if kind is None:  # pragma: no cover - collect が先に止める
        raise OutsideWeekRecord(f"{s} はどの曜日の種類にも入らない")
    if key == "kind_slot":
        return (kind, s.slot)
    if key == "period_kind_slot":
        return (s.label.year, kind, s.slot)
    raise ValueError(f"補正の鍵が違う: {key!r}")


def overlap_days(
    overlaps: Iterable[Overlap], form: str, kind_set: str, key: str = "kind_slot"
) -> dict[CorrKey, int]:
    """補正の鍵ごとの、重なりの分のある取引日の数（通貨と取引日の組を数える）。"""
    days: dict[CorrKey, set[tuple[str, date]]] = defaultdict(set)
    for o in overlaps:
        days[corr_key(form, kind_set, o.slot, key)].add((o.pair, o.slot.start_date))
    return {k: len(v) for k, v in days.items()}


def _measure(
    overlaps: Iterable[Overlap],
    form: str,
    index: int,
    kind_set: str,
    key: str,
    ratio_agg: str | None,
) -> dict[CorrKey, Fraction]:
    """鍵ごとの補正の値（取引日ごとにまとめてから測る。2026-12-19 の答え: 仮置き 7 = B）。

    取引日は「通貨 × 取引日」で数える。差: 日ごとの（代表値 − 列）の平均を、日の間で平均する。
    倍率: ``day_ratio_mean`` は日ごとの（代表値の和 ÷ 列の和）の平均、``day_mean_ratio`` は
    日ごとの代表値の平均の平均 ÷ 日ごとの列の平均の平均。分母が 0 なら止める。
    """
    by_day: dict[CorrKey, dict[tuple[str, date], list[Fraction]]] = defaultdict(dict)
    for o in overlaps:
        day = by_day[corr_key(form, kind_set, o.slot, key)].setdefault(
            (o.pair, o.slot.start_date), [Fraction(0), Fraction(0), Fraction(0)]
        )
        day[0] += o.reps[index]
        day[1] += o.column
        day[2] += 1
    out: dict[CorrKey, Fraction] = {}
    for k, days in by_day.items():
        rows = list(days.values())
        if form.startswith("diff"):
            out[k] = sum(((r - c) / n for r, c, n in rows), Fraction(0)) / len(rows)
        elif ratio_agg == "day_ratio_mean":
            if any(c == 0 for _r, c, _n in rows):
                raise InsufficientMaterial(
                    "倍率の補正で、列の和が 0 の取引日がある。日ごとの比を測れないので止めた"
                )
            out[k] = sum((r / c for r, c, _n in rows), Fraction(0)) / len(rows)
        elif ratio_agg == "day_mean_ratio":
            mean_col = sum((c / n for _r, c, n in rows), Fraction(0))
            if mean_col == 0:
                raise InsufficientMaterial(
                    "倍率の補正で、列の平均が 0 の鍵がある。倍率を測れないので止めた"
                )
            out[k] = sum((r / n for r, _c, n in rows), Fraction(0)) / mean_col
        else:
            raise ValueError(f"倍率のまとめ方が違う: {ratio_agg!r}")
    return out


@dataclass(frozen=True, slots=True)
class Fit:
    """測った補正。``own`` は自分の通貨で測った値（まとめ方 ``per_pair`` の tick の通貨だけ）。"""

    pooled: dict[CorrKey, Fraction]
    own: dict[str, dict[CorrKey, Fraction]]

    def value(self, pair: str, key: CorrKey) -> Fraction:
        table = self.own.get(pair, self.pooled)
        if key not in table:
            raise InsufficientMaterial(
                f"{pair} の補正の鍵 {key} に材料が無い。補正を当てられないので止めた"
            )
        return table[key]


def correction(
    overlaps: Sequence[Overlap],
    form: str,
    rep: str,
    kind_set: str,
    *,
    pooling: str = "pooled",
    key: str = "kind_slot",
    ratio_agg: str | None = None,
) -> Fit:
    """補正の値を、tick を使う週の重なりの分から測る（ポイント。第5.2節の 3）。

    まとめ方・鍵・倍率のまとめ方は人間が決める（2 回目の確認ページ）。差は列に足し、倍率は列に
    掛ける。
    """
    if form not in CORRECTION_FORMS:
        raise ValueError(f"補正の形が違う: {form!r}")
    if pooling not in CORRECTION_POOLINGS:
        raise ValueError(f"補正のまとめ方が違う: {pooling!r}")
    if key not in CORRECTION_KEYS:
        raise ValueError(f"補正の鍵が違う: {key!r}")
    if form.startswith("ratio") != (ratio_agg is not None):
        raise ValueError("倍率のまとめ方は、倍率の形のときだけ渡す")
    index = REPRESENTATIVES.index(rep)
    # 測るのは、選んだまとめ方が使う物だけ（使わない測りが止まって、使う値まで止めないため）。
    if pooling == "pooled":
        return Fit(_measure(overlaps, form, index, kind_set, key, ratio_agg), {})
    by_pair = {
        pair: _measure(
            [o for o in overlaps if o.pair == pair], form, index, kind_set, key, ratio_agg
        )
        # tick のある通貨は、重なりの分が無くても自分の通貨の表を持つ（空なら当てるときに止まる。
        # まとめた値に黙って代えない。2 回目の答え 4・8）。
        for pair in sorted(set(TICK_PAIRS) | {o.pair for o in overlaps})
    }
    if pooling == "per_pair":
        return Fit(_measure(overlaps, form, index, kind_set, key, ratio_agg), by_pair)
    keys = {k for table in by_pair.values() for k in table}
    equal: dict[CorrKey, Fraction] = {}
    for k in sorted(keys, key=json.dumps):
        values = [table[k] for table in by_pair.values() if k in table]
        equal[k] = sum(values, Fraction(0)) / len(values)
    return Fit(equal, {})


def _apply(form: str, value: Fraction, n_col: int, sum_col: int) -> Fraction:
    if form.startswith("diff"):
        return sum_col + n_col * value
    return sum_col * value


# --- 出どころの間の比べの表（第11.1節の (2) の 2） ------------------------------------------


def _fit_variants() -> list[tuple[str, str, str | None]]:
    """比べの表に並べる（補正の形, まとめ方, 倍率のまとめ方）の組。"""
    out: list[tuple[str, str, str | None]] = []
    for form in CORRECTION_FORMS:
        aggs: tuple[str | None, ...] = RATIO_AGGREGATIONS if form.startswith("ratio") else (None,)
        for pooling in CORRECTION_POOLINGS:
            for agg in aggs:
                out.append((form, pooling, agg))
    return out


def _variant_name(form: str, pooling: str, agg: str | None) -> str:
    return "|".join(x for x in (form, pooling, agg) if x is not None)


def comparison_table(overlaps: Sequence[Overlap]) -> dict[str, Any]:
    """列と tick の 1 分ごとの代表値の比べ（値の水準は出さない。出どころの間の差だけ）。

    - 一致の割合（代表値ごと）。
    - 補正の後に残る差の平均（ポイント）を、補正の形 × まとめ方 × 倍率のまとめ方ごと、通貨ごとに
      並べる。マスごとの形は鍵 ``kind_slot``・曜日の種類 3 つで測る。残る差は補正を測ったのと同じ
      材料の中の数で、細かい案ほど小さく出る（材料の件数と並べて読む）。
    - 材料の件数: 通貨ごとの重なりの分と取引日、鍵の候補ごとの材料の厚さ。
    """
    fits: dict[tuple[str, str, str | None, str], Fit | None] = {}
    for rep in REPRESENTATIVES:
        for form, pooling, agg in _fit_variants():
            try:
                fits[(form, pooling, agg or "", rep)] = correction(
                    overlaps, form, rep, "3", pooling=pooling, ratio_agg=agg
                )
            except InsufficientMaterial:
                fits[(form, pooling, agg or "", rep)] = None

    def summarize(rows: Sequence[Overlap]) -> dict[str, Any]:
        n = len(rows)
        if n == 0:
            return {"overlap_minutes": 0, "overlap_days": 0}
        match = {
            rep: _pct(sum(1 for o in rows if o.reps[i] == o.column), n)
            for i, rep in enumerate(REPRESENTATIVES)
        }
        residual: dict[str, dict[str, str]] = {}
        for i, rep in enumerate(REPRESENTATIVES):
            row: dict[str, str] = {
                "none": _num(sum((abs(o.reps[i] - o.column) for o in rows), Fraction(0)) / n)
            }
            for form, pooling, agg in _fit_variants():
                fit = fits[(form, pooling, agg or "", rep)]
                name = _variant_name(form, pooling, agg)
                if fit is None:
                    row[name] = "測れない"
                    continue
                total = Fraction(0)
                for o in rows:
                    value = fit.value(o.pair, corr_key(form, "3", o.slot))
                    corrected = o.column + value if form.startswith("diff") else o.column * value
                    total += abs(o.reps[i] - corrected)
                row[name] = _num(total / n)
            residual[rep] = row
        return {
            "overlap_minutes": n,
            "overlap_days": len({(o.pair, o.slot.start_date) for o in rows}),
            "match_percent": match,
            "mean_abs_residual_points": residual,
        }

    out: dict[str, Any] = {"pooled": summarize(overlaps)}
    for pair in TICK_PAIRS:
        out[pair] = summarize([o for o in overlaps if o.pair == pair])
    material: dict[str, dict[str, int]] = {
        "global": _spread_of(overlap_days(overlaps, "diff_global", "3")),
        "kind_slot3": _spread_of(overlap_days(overlaps, "diff_cell", "3", "kind_slot")),
        "kind_slot5": _spread_of(overlap_days(overlaps, "diff_cell", "5", "kind_slot")),
        "period_kind_slot3": _spread_of(
            overlap_days(overlaps, "diff_cell", "3", "period_kind_slot")
        ),
        "slot": _spread_of(overlap_days(overlaps, "diff_cell", "3", "slot")),
    }
    for pair in TICK_PAIRS:
        own = [o for o in overlaps if o.pair == pair]
        material[f"pair_kind_slot3|{pair}"] = _spread_of(
            overlap_days(own, "diff_cell", "3", "kind_slot")
        )
    out["correction_material"] = material
    return out


def _spread_of(days: Mapping[CorrKey, int]) -> dict[str, int]:
    values = sorted(days.values())
    return {
        "keys_with_material": len(values),
        "min_days": values[0] if values else 0,
        "max_days": values[-1] if values else 0,
    }


def _pct(k: int, n: int) -> str:
    return str((Decimal(k) * 100 / Decimal(n)).quantize(Decimal("0.1"), ROUND_HALF_EVEN))


def _num(x: Fraction) -> str:
    return _plain(_frac_to_decimal(x, Decimal("0.01")))


def _frac_to_decimal(x: Fraction, quantum: Decimal) -> Decimal:
    """分数を ``quantum`` の桁に偶数丸めする（文脈に頼らない整数の計算）。"""
    exponent = quantum.as_tuple().exponent
    if not isinstance(exponent, int):  # pragma: no cover - 有限の値だけを渡す
        raise ValueError("有限の桁だけ")
    scaled = x * Fraction(10) ** (-exponent)
    q, r = divmod(scaled.numerator, scaled.denominator)
    twice = 2 * r
    if twice > scaled.denominator or (twice == scaled.denominator and q % 2 == 1):
        q += 1
    return Decimal(q).scaleb(exponent)


def _plain(d: Decimal) -> str:
    return format(d, "f")


# --- 段 ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BuildParams:
    """人間が決める値（第11.1節の (2) の 2・9）。どれも既定値を置かない。"""

    delta: Fraction
    z: Fraction
    p: Fraction
    representative: str
    correction_form: str
    correction_min_days: int
    correction_pooling: str
    correction_key: str
    ratio_aggregation: str | None

    def __post_init__(self) -> None:
        if self.representative not in REPRESENTATIVES:
            raise ValueError(f"代表値の名前が違う: {self.representative!r}")
        if self.correction_form not in CORRECTION_FORMS:
            raise ValueError(f"補正の形が違う: {self.correction_form!r}")
        if self.correction_pooling not in CORRECTION_POOLINGS:
            raise ValueError(f"補正のまとめ方が違う: {self.correction_pooling!r}")
        if self.correction_key not in CORRECTION_KEYS:
            raise ValueError(f"補正の鍵が違う: {self.correction_key!r}")
        if self.correction_form.startswith("ratio"):
            if self.ratio_aggregation not in RATIO_AGGREGATIONS:
                raise ValueError("倍率の形には、倍率のまとめ方が要る")
        elif self.ratio_aggregation is not None:
            raise ValueError("倍率のまとめ方は、倍率の形のときだけ渡す")
        if self.correction_min_days < 1:
            raise ValueError("補正の材料の線は 1 以上の取引日の数")
        required_count(self.delta, self.z, self.p)


@dataclass(slots=True)
class Inputs:
    """段に渡す読み込み済みの材料（試験は人工の物を渡す）。"""

    materials: dict[str, Material]
    calendar: set[Slot]
    #: 識別の材料に入る、材料と道具のハッシュ。
    hashes: dict[str, Any]
    #: 何から作ったかの手がかり（``built_from``。識別の材料に入れない）。
    built_from: dict[str, Any]


def code_hashes() -> dict[str, Any]:
    """表の値を決めるコード（この道具と ``SHARED_CODE``）の SHA-256。読み込んだファイルで計算。"""
    shared: dict[str, str] = {}
    for name, module in SHARED_CODE.items():
        if module.__file__ is None:  # pragma: no cover - どれも普通のファイル
            raise ScanRefused(f"{name} のファイルの場所が分からない")
        shared[name] = _sha256(Path(module.__file__))
    return {"tool_sha256": _sha256(Path(__file__)), "shared_code_sha256": shared}


def built_from(code_root: Path) -> dict[str, Any]:
    """作ったコミットと、依存を固定するファイルのハッシュ（記録だけ。どこでも照らさない）。

    読めなければ、材料を読む前に止める（後から足すと表の作り直しになるため）。版管理に入っていない
    ファイルは、直しの有無に数えない。
    """

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=code_root, capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        return {
            "git_commit": git("rev-parse", "HEAD"),
            "uncommitted_changes": bool(git("status", "--porcelain", "--untracked-files=no")),
            "dependency_lock": {"path": LOCK_FILE, "sha256": _sha256(code_root / LOCK_FILE)},
        }
    except (OSError, subprocess.CalledProcessError) as error:
        raise ScanRefused(
            f"作ったコミットか {LOCK_FILE} が読めない（{type(error).__name__}）。"
            "表の記録に残せないので、材料を読む前に止めた"
        ) from None


def load_inputs(
    csv_root: Path,
    bar_reader: BarReader,
    repo_root: Path = Path("."),
    pairs: Sequence[str] = PAIRS,
    log: Callable[[str], None] = lambda _m: None,
) -> Inputs:
    """承認済みの表・カレンダー・銘柄の刻みを読み、通貨ごとに材料を集計する。"""
    # 走りの途中でファイルが直されても、読み込んだコードのハッシュが残るように、先に計算する。
    code = code_hashes()
    clue = built_from(Path(__file__).resolve().parents[2])
    table = load_time_rule_table(repo_root / TICK_TABLE, repo_root / TICK_APPROVED)
    calendar = load_calendar(repo_root / CALENDAR)
    cal = calendar_slots(calendar)
    sessions = open_sessions(calendar)
    materials: dict[str, Material] = {}
    symbols: dict[str, str] = {}
    for pair in pairs:
        log(f"{pair}: 読む")
        spec_path = repo_root / SYMBOLS / f"{pair}.yaml"
        spec = load_symbol_spec(spec_path)
        point = spec.price_tick
        if spec.pip_size != point * POINTS_PER_PIP:
            # 補正は 4 通貨の重なりをポイントでまとめて測り、8 通貨に当てる（仮置き 6）。
            # 1 pip あたりのポイントの数が通貨で違うと、まとめた値の意味が変わるので止める。
            raise ScanRefused(f"{pair} の 1 pip が {POINTS_PER_PIP} ポイントでない")
        symbols[pair] = _sha256(spec_path)
        tick: TickRead | None = None
        marks: dict[date, TimeRuleMark] = {}
        if pair in TICK_PAIRS:
            tick = tick_minutes(csv_root, pair, table, point)
            files, _ = tt.tick_files(csv_root, pair)
            marks = tick_weeks(table, pair, file_sundays(files))
        materials[pair] = collect(pair, bar_reader(pair), point, tick, marks, sessions=sessions)
    hashes = {
        "tick_time_table": {"id": table.table_id, "version": table.version, "sha256": table.sha256},
        "calendar": {"path": str(CALENDAR), "sha256": _sha256(repo_root / CALENDAR)},
        "symbols": symbols,
        "mt5_snapshots": {p: MT5_SNAPSHOTS[p] for p in pairs},
        "tick_files": {p: m.tick.files for p, m in materials.items() if m.tick is not None},
        **code,
    }
    return Inputs(materials=materials, calendar=cal, hashes=hashes, built_from=clue)


def _all_overlaps(inputs: Inputs) -> list[Overlap]:
    return [o for m in inputs.materials.values() for o in m.overlaps]


def _pair_summary(m: Material) -> dict[str, Any]:
    out: dict[str, Any] = {"counts": dict(m.counts), "weeks": dict(m.weeks)}
    if m.tick is not None:
        out["ticks"] = {
            "used": m.tick.ticks_used,
            "other_weeks_not_used": m.tick.ticks_other_weeks,
            "outside_research_not_used": m.tick.ticks_outside_research,
            "outside_file_coverage": m.tick.ticks_outside_coverage,
            "files_not_opened": list(m.tick.skipped_files),
        }
    return out


def _candidate_summary(counts: Mapping[Cell, CellCounts]) -> dict[str, int]:
    req = [c for c in counts.values() if c.required]
    return {
        "required_cells": len(req),
        "record_only_cells": sum(1 for c in req if c.calendar_days == 0),
        "min_calendar_days": min((c.calendar_days for c in req), default=0),
        "min_observed_days": min((c.observed_days for c in req), default=0),
    }


def survey(inputs: Inputs, out_dir: Path) -> dict[str, Any]:
    """件数と比べの表だけを出す（人間が決める値を受け取らない。値は書かない）。"""
    _refuse_existing(out_dir, ["survey.json", "cells_*.json"])
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs: dict[str, Any] = {}
    for pair, m in inputs.materials.items():
        cands: dict[str, Any] = {}
        for split, kinds in CANDIDATES:
            counts = partition_counts(m.days, inputs.calendar, split, kinds)
            cands[f"{split}_{kinds}"] = _candidate_summary(counts)
            _write_cells(out_dir / f"cells_{pair}_{split}_{kinds}.json", counts)
        pairs[pair] = {**_pair_summary(m), "candidates": cands}
    summary = {
        "format_version": FORMAT_VERSION,
        "stage": "survey",
        "research_period": ["2017-01-01", "2024-01-01"],
        "inputs": inputs.hashes,
        "built_from": inputs.built_from,
        "pairs": pairs,
        "comparison": comparison_table(_all_overlaps(inputs)),
    }
    _write_json(out_dir / "survey.json", summary)
    return summary


def build(
    inputs: Inputs,
    params: BuildParams,
    out_dir: Path,
    tables_root: Path,
    series_dir: Path,
) -> dict[str, Any]:
    """件数の決まりで分け方を決め、補正を当て、マスの値を表の版の置き場にだけ書く。

    表の版は ``tables_root/<表の版の識別子>/`` に、``manifest.json``（版管理で追う。値を含まない）と
    ``table.csv``（値。版管理の外）と ``correction.json``（補正の値。版管理の外）で書く（形は
    ``odyssey_fx.marketdata.domain.spread_table``。D50 の実装 PR 2）。manifest の承認の欄は空
    （``null``）で、表の版の承認（PR 5）で人間が埋める。分ごとの系列（値を含む）は ``series_dir`` に
    通貨ごとの parquet で書く。どれも版管理の外に置く（決定 P8・P9）。作りの記録（``out_dir`` の
    manifest）にはハッシュと件数だけを書く。
    """
    _refuse_existing(out_dir, ["manifest.json"])
    _refuse_existing(series_dir, ["series_*.parquet"])
    # 表の版の置き場は、記録（manifest とその一時ファイル）と系列のフォルダの外に置く。同じフォルダ
    # だと名前の取り合わせしだいで後の書き込みに上書きされうるので、フォルダで拒む。
    if tables_root.resolve() in {out_dir.resolve(), series_dir.resolve()}:
        raise ScanRefused(
            f"{tables_root} は記録か系列の出力先と同じフォルダにある。別のフォルダにする"
        )
    n = required_count(params.delta, params.z, params.p)
    overlaps = _all_overlaps(inputs)
    chosen: dict[str, tuple[str, str]] = {}
    counts_by_pair: dict[str, dict[Cell, CellCounts]] = {}
    for pair, m in inputs.materials.items():
        by_candidate = {
            (split, kinds): partition_counts(m.days, inputs.calendar, split, kinds)
            for split, kinds in CANDIDATES
        }
        try:
            chosen[pair] = choose_partition(by_candidate, n)
        except InsufficientMaterial as exc:
            raise InsufficientMaterial(f"{pair}: {exc}") from None
        counts_by_pair[pair] = by_candidate[chosen[pair]]
    form = params.correction_form
    ckey = params.correction_key
    pooling = params.correction_pooling
    own_pairs = (
        set(TICK_PAIRS) & set(inputs.materials) if pooling == "per_pair" else set()
    )  # 自分の通貨の材料で測る通貨（重なりの分の有無で減らさない）
    fits: dict[str, Fit] = {}
    material: dict[str, dict[str, int]] = {}
    for kinds in sorted({k for _s, k in chosen.values()}):
        days = overlap_days(overlaps, form, kinds, ckey)
        own_days = {
            pair: overlap_days([o for o in overlaps if o.pair == pair], form, kinds, ckey)
            for pair in own_pairs
        }
        needed: set[tuple[str | None, CorrKey]] = set()
        for pair, m in inputs.materials.items():
            if chosen[pair][1] != kinds:
                continue
            scope = pair if pair in own_pairs else None
            needed |= {
                (scope, corr_key(form, kinds, s, ckey)) for s, d in m.days.items() if d.n_col
            }
        short = sum(
            1
            for scope, k in needed
            if (days if scope is None else own_days[scope]).get(k, 0) < params.correction_min_days
        )
        material[kinds] = {**_spread_of(days), "needed_keys": len(needed), "short_keys": short}
        if short:
            raise InsufficientMaterial(
                f"補正の材料（重なりの分のある取引日）が線 {params.correction_min_days} に足りない"
                f"鍵が {short} 個ある（曜日の種類 {kinds} つ）。表を作らずに止めた（D50 第11.1節の"
                " (2) の 9。人間に問う）"
            )
        fits[kinds] = correction(
            overlaps,
            form,
            params.representative,
            kinds,
            pooling=pooling,
            key=ckey,
            ratio_agg=params.ratio_aggregation,
        )
    rows: list[sp.TableRow] = []
    partitions: dict[str, sp.SymbolPartition] = {}
    manifest_pairs: dict[str, Any] = {}
    for pair, m in inputs.materials.items():
        split, kinds = chosen[pair]
        fit = fits[kinds]
        per_cell: dict[Cell, list[Fraction]] = defaultdict(list)
        material_days: dict[Cell, list[int]] = defaultdict(lambda: [0, 0, 0])
        for s, d in m.days.items():
            if not d.observed:
                continue
            key = cell_key(split, kinds, s)
            col = (
                _apply(form, fit.value(pair, corr_key(form, kinds, s, ckey)), d.n_col, d.sum_col)
                if d.n_col
                else Fraction(0)
            )
            tick_sum = d.sum_rep.get(params.representative, Fraction(0))
            per_cell[key].append((tick_sum + col) / (d.n_col + d.n_tick))
            md = material_days[key]
            md[0 if d.n_col == 0 else 1 if d.n_tick == 0 else 2] += 1
        quantum = Decimal(m.point).scaleb(-VALUE_EXTRA_DIGITS)
        pair_rows: list[sp.TableRow] = []
        negative = 0
        for key in sorted(counts_by_pair[pair]):
            c = counts_by_pair[pair][key]
            if not c.required:
                continue
            day_means = per_cell[key]
            mean_points = sum(day_means, Fraction(0)) / len(day_means)
            negative += mean_points < 0
            if mean_points < 0:
                continue
            period, kind, slot = key
            md = material_days[key]
            pair_rows.append(
                sp.TableRow(
                    symbol=pair,
                    period=period,
                    kind=kind,
                    slot=slot,
                    value=_frac_to_decimal(mean_points * Fraction(m.point), quantum),
                    tick_days=md[0],
                    column_days=md[1],
                    both_days=md[2],
                )
            )
        if negative:
            raise InsufficientMaterial(
                f"{pair}: 補正を当てた後の値が負のマスがある。表を作らずに止めた"
                "（数と値は出さない）"
            )
        rows.extend(pair_rows)
        partitions[pair] = sp.SymbolPartition(period_split=split, kind_set=kinds)
        manifest_pairs[pair] = {
            **_pair_summary(m),
            "partition": {"period": split, "kinds": kinds},
            "cells": len(pair_rows),
            "cell_days_by_material": {
                "tick": sum(r.tick_days for r in pair_rows),
                "column": sum(r.column_days for r in pair_rows),
                "both": sum(r.both_days for r in pair_rows),
            },
        }
    params_out = {
        "delta": str(params.delta),
        "z": str(params.z),
        "p": str(params.p),
        "n": n,
        "representative": params.representative,
        "correction_form": form,
        "correction_min_days": params.correction_min_days,
        "correction_pooling": pooling,
        "correction_key": ckey,
        "ratio_aggregation": params.ratio_aggregation,
    }
    identity = sp.identity_material(rows, partitions, params_out, inputs.hashes)
    version = sp.version_id(identity)
    version_dir = tables_root / version
    if version_dir.exists():
        raise ScanRefused(f"表の版 {version} は既にある。上書きしない")
    correction_doc = {
        "note": "幅の表の補正の値（D50 第5.2節）。版管理の外に置く。"
        "エージェントは開かない（決定 P9）",
        "correction": {
            kinds: {
                scope: [
                    {"key": None if k is None else list(k), "value": _fraction_text(v)}
                    for k, v in sorted(table.items(), key=lambda kv: json.dumps(kv[0]))
                ]
                for scope, table in [("pooled", fit.pooled), *sorted(fit.own.items())]
            }
            for kinds, fit in fits.items()
        },
    }
    table_bytes = sp.table_csv_bytes(rows)
    correction_bytes = json.dumps(
        correction_doc, ensure_ascii=False, indent=1, sort_keys=True
    ).encode("utf-8")
    table_manifest = {
        "schema": sp.MANIFEST_SCHEMA,
        "id": version,
        "research_part_digest": identity["research_part_digest"],
        "identity": identity,
        "table": {
            "file": sp.TABLE_FILE,
            "sha256": hashlib.sha256(table_bytes).hexdigest(),
            "rows": len(rows),
        },
        "correction": {
            "file": CORRECTION_FILE,
            "sha256": hashlib.sha256(correction_bytes).hexdigest(),
        },
        "summary": {"pairs": manifest_pairs, "correction_material": material},
        # 手がかりだけ（照らさない）。識別の材料に入れると、同じコードと材料から作り直しても、
        # コミットが違うだけで識別子が変わる。
        "built_from": inputs.built_from,
        # 表の版の承認（PR 5）で人間が埋める（承認前の表の版は run が読めない）。
        "approval": None,
    }
    series_dir.mkdir(parents=True, exist_ok=True)
    series_sha: dict[str, str] = {}
    for pair, m in inputs.materials.items():
        path = series_dir / f"series_{pair}.parquet"
        series = m.series if m.series is not None else pl.DataFrame(schema=dict(SERIES_SCHEMA))
        series.write_parquet(path)
        series_sha[pair] = _sha256(path)
    _write_version(
        version_dir,
        {
            sp.TABLE_FILE: table_bytes,
            CORRECTION_FILE: correction_bytes,
            "manifest.json": (
                json.dumps(table_manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
            ).encode("utf-8"),
        },
    )
    manifest = {
        "format_version": FORMAT_VERSION,
        "stage": "build",
        "research_period": ["2017-01-01", "2024-01-01"],
        "inputs": inputs.hashes,
        "built_from": inputs.built_from,
        "params": params_out,
        "correction_material": material,
        "pairs": manifest_pairs,
        "table_version": {
            "id": version,
            "research_part_digest": identity["research_part_digest"],
            "table_sha256": table_manifest["table"]["sha256"],
        },
        "series_files_sha256": series_sha,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_json(out_dir / "manifest.json", manifest)
    return manifest


def _write_version(version_dir: Path, files: Mapping[str, bytes]) -> None:
    """表の版の置き場を組み立ての途中の名前に書き、書き終えてから最終の名前に移す（上書きしない）。"""
    staging = version_dir.with_name(f".staging-{version_dir.name}")
    if staging.exists():
        raise ScanRefused(f"{staging} が残っている。前の走りの途中の物を人間が確かめてから消す")
    staging.mkdir(parents=True)
    for name, body in sorted(files.items()):
        (staging / name).write_bytes(body)
    if version_dir.exists():  # pragma: no cover - 書く前に確かめ済み（同時の走りだけ）
        raise ScanRefused(f"表の版 {version_dir.name} は既にある。上書きしない")
    staging.rename(version_dir)


def _refuse_existing(out_dir: Path, patterns: Sequence[str]) -> None:
    """出力先に前の成果物があれば、書き始める前に止める（上書きしない。既定は失敗）。"""
    found = sorted(p.name for pattern in patterns for p in out_dir.glob(pattern))
    if found:
        raise ScanRefused(
            f"{out_dir} に前の成果物 {', '.join(found)} がある。上書きしない（別の場所に出す）"
        )


def _fraction_text(x: Fraction) -> str:
    return f"{x.numerator}/{x.denominator}"


def _slot_clock(slot: int) -> str:
    minutes = (BOUNDARY.hour * 60 + BOUNDARY.minute + slot * 15) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _write_cells(path: Path, counts: Mapping[Cell, CellCounts]) -> None:
    _write_json(
        path,
        [
            {
                "period": k[0],
                "kind": k[1],
                "slot": k[2],
                "calendar_days": c.calendar_days,
                "observed_days": c.observed_days,
                "has_record": c.has_record,
            }
            for k, c in sorted(counts.items())
        ],
    )


def _write_json(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
    )
    tmp.replace(path)


def _sha256(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


# --- 1 分足の読み口 ---------------------------------------------------------------------------


def _minute_record(manifest: SnapshotManifest, pair: str) -> PartitionRecord:
    found = [
        r
        for r in manifest.partitions
        if str(r.partition_id.series.symbol) == pair
        and r.partition_id.series.timeframe.id == "1m"
        and r.partition_id.series.basis is PriceBasis.BID
    ]
    if len(found) != 1:
        raise ScanRefused(f"{pair} の 1 分足の partition が {len(found)} 個（1 個だけを読む）")
    return found[0]


def snapshot_bar_reader(snapshots_root: Path, repo_root: Path = Path(".")) -> BarReader:
    """研究用 snapshot の 1 分足の時刻とスプレッドの列だけを、研究期間に絞って読む口。"""
    store = ParquetSnapshotStore(root=snapshots_root)
    mt5_table = load_time_rule_table(repo_root / tt.MT5_TABLE, repo_root / tt.MT5_APPROVED)

    def read(pair: str) -> pl.DataFrame:
        snapshot_id = MT5_SNAPSHOTS[pair]
        snap = store.open_readable(snapshot_id)
        mt5 = snap.manifest.conversion.mt5
        if mt5 is None or mt5.time_rule_table.variant.value != "standard":
            raise ScanRefused(f"{snapshot_id} は MT5 の表の標準の組の snapshot ではない")
        if mt5.time_rule_table.sha256 != mt5_table.sha256:
            raise ScanRefused(f"{snapshot_id} の時刻の規則の表が承認済みの MT5 の表と違う")
        record = _minute_record(snap.manifest, pair)
        tt.require_research_partition(record)
        require_partition_read_allowed(record.partition_id, None, snapshot_id)
        path = store.partition_file(snapshot_id, record.partition_id)
        return (
            pl.scan_parquet(path)
            .select("bar_start", "spread")
            .filter(
                (pl.col("bar_start") >= "2017-01-01T00:00:00Z")
                & (pl.col("bar_start") < "2024-01-01T00:00:00Z")
            )
            .select(
                minute=pl.col("bar_start")
                .str.strptime(pl.Datetime("us", "UTC"), "%Y-%m-%dT%H:%M:%SZ")
                .dt.epoch("s"),
                spread=pl.col("spread").cast(pl.Int64),
            )
            .collect()
        )

    return read


# --- 出力の文 ---------------------------------------------------------------------------------


def survey_markdown(summary: Mapping[str, Any]) -> str:
    """件数と比べの表の Markdown（値の水準は無い）。"""
    lines = ["## 分け方の候補ごとのマスの件数（値を持たなければならないマス）", ""]
    lines.append(
        "| 通貨 | 分け方 | マスの数 | 記録だけのマス | カレンダーの件数の最小"
        " | 観測のある取引日の最小 |"
    )
    lines.append("|---|---|---|---|---|---|")
    for pair, p in summary["pairs"].items():
        for name, c in p["candidates"].items():
            lines.append(
                f"| {pair} | {name} | {c['required_cells']} | {c['record_only_cells']} | "
                f"{c['min_calendar_days']} | {c['min_observed_days']} |"
            )
    lines += ["", "## 材料の分の数", ""]
    lines.append("| 通貨 | 記録 | 列 | tick | 列が負 | tick の無い分 | 重なり |")
    lines.append("|---|---|---|---|---|---|---|")
    for pair, p in summary["pairs"].items():
        c = p["counts"]
        lines.append(
            f"| {pair} | {c['records']} | {c['column_minutes']} | {c['tick_minutes']} | "
            f"{c['missing_negative_column']} | {c['missing_no_tick']} | {c['overlap_minutes']} |"
        )
    pooled = summary["comparison"]["pooled"]
    lines += ["", "## 列と tick の代表値の一致の割合（%。重なりの分）", ""]
    if pooled.get("overlap_minutes"):
        lines.append("| 代表値 | " + " | ".join(REPRESENTATIVES) + " |")
        lines.append("|---|" + "---|" * len(REPRESENTATIVES))
        lines.append(
            "| 4 通貨 | " + " | ".join(pooled["match_percent"][r] for r in REPRESENTATIVES) + " |"
        )
    else:
        lines.append("重なりの分が無い")
    return "\n".join(lines) + "\n"


def _fraction_arg(text: str) -> Fraction:
    return Fraction(Decimal(text))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="stage", required=True)
    for name in ("survey", "build"):
        p = sub.add_parser(name)
        p.add_argument("--csv-root", type=Path, required=True)
        p.add_argument("--snapshots", type=Path, required=True)
        p.add_argument("--out-dir", type=Path, required=True)
        if name == "build":
            p.add_argument("--tables-root", type=Path, required=True)
            p.add_argument("--series-dir", type=Path, required=True)
            p.add_argument("--delta", type=_fraction_arg, required=True)
            p.add_argument("--z", type=_fraction_arg, required=True)
            p.add_argument("--p", type=_fraction_arg, required=True)
            p.add_argument("--representative", choices=REPRESENTATIVES, required=True)
            p.add_argument("--correction-form", choices=CORRECTION_FORMS, required=True)
            p.add_argument("--correction-min-days", type=int, required=True)
            p.add_argument("--correction-pooling", choices=CORRECTION_POOLINGS, required=True)
            p.add_argument("--correction-key", choices=CORRECTION_KEYS, required=True)
            p.add_argument("--ratio-aggregation", choices=RATIO_AGGREGATIONS, default=None)
    args = parser.parse_args(argv)
    inputs = load_inputs(args.csv_root, snapshot_bar_reader(args.snapshots), log=print)
    if args.stage == "survey":
        print(survey_markdown(survey(inputs, args.out_dir)))
        return 0
    params = BuildParams(
        args.delta,
        args.z,
        args.p,
        args.representative,
        args.correction_form,
        args.correction_min_days,
        args.correction_pooling,
        args.correction_key,
        args.ratio_aggregation,
    )
    manifest = build(inputs, params, args.out_dir, args.tables_root, args.series_dir)
    version = manifest["table_version"]
    print(f"幅の表の版: {args.tables_root / version['id']}（承認前。manifest の approval は空）")
    print(f"研究の期間の部分のダイジェスト: {version['research_part_digest']}")
    print(f"table.csv の SHA-256: {version['table_sha256']}")
    print(f"N = {manifest['params']['n']}")
    for pair, p in manifest["pairs"].items():
        print(f"{pair}: 分け方 {p['partition']}、マス {p['cells']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
