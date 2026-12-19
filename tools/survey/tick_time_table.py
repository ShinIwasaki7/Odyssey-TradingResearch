"""tick の CSV 用の時刻の規則の表の案を作る道具（D50 第5.2.1節）。

設計 D50 v0.4 の決定（D50-11 の 5 回目の答え B・D50-12 の 5 回目の答え A・
D50-13 (b)）による。OANDA が配布した tick の CSV（売値と買値。
4 通貨）の時刻を UTC に直す規則を、週ごとに「確認済み / 仮定付き」で判定し、MT5 の 1 分足の
時刻の規則の表（``time_rule_table_v1.yaml``。D12 §11.7.10）と同じ書式の表の案を書く。
手元のファイルだけを読む（ネットにつながない。追加の取得をしない）。戦略の成績は読まない。

判定の条件は、MT5 の表の判定条件 版 2（D12 §11.7.9）を tick の CSV に読み替えたもの
（D50 第5.2.1節の読み替えの表）だけ。条件の数値は前例の道具（``mt5_time_survey``・
``mt5_api_probe``）の定数をそのまま使う:

- C1: 境界は金曜の閉場の側（週の最後の tick）だけを使い、日曜の開場は使わない。
- C2-a: 米欧の間の週（候補の規則で変換が違う週）の金曜の閉場の位置が、候補（米国式・
  欧州式）のうち 1 つにだけ合い（±``TOLERANCE_MINUTES`` 分は境界付近の更新時刻の差の
  補助）、かつ C3 と C7 を満たす。
- C3: 同じ年・同じ通貨の両方冬の週の金曜の閉場が既知のずれ（+2 時間）で読める。対照の週は
  手元の tick にあるその年・その通貨の両方冬の週の全部。1 つでも読めない・+2 でないなら
  満たさない。対照が無ければ満たさない（C8）。
- C7: tick の売値で作った 1 分足と MT5 の 1 分足（承認済みの MT5 の表の標準仮説で UTC に
  直した研究用 snapshot。決定 D50-13 (b)）の比べが示すずれが、閉場が支持した規則がその週の
  足の時刻で与えるずれと同じ（版 2 の読み。D12-64 (a)）。示すずれは、4 値の完全一致が
  ``EXACT_RATIO`` 以上のずれがあればそのずれ、無ければ終値の差の中央値が最小のずれ。
  最小が並べば判別できない（C8 (iii)）。比べた足が無ければ比べられない（C8 (ii)）。
- C2-b: MT5 の 1 分足との 4 値の完全一致が比べた足の ``EXACT_RATIO`` 以上で、そのずれが
  候補のうち 1 つにだけ合う。
- C4: 境界の検査・差の統計・通貨の間の一致だけでは確認済みにしない。C2-a か C2-b を
  満たしても、ほかの判別材料（閉場・比べ）が別の規則を示せば仮定付きにする（前例
  ``current_classification`` の食い違いの扱い）。
- C5: 通貨ごと・週ごとに判定する。C6: 各行に判定条件の版を書く。
- C8: 比較材料なし（その週の tick の CSV が手元に無い）・比較不能・判別できない週は
  仮定付き。循環の週（比べ相手の MT5 の週が、配布 CSV との一致を根拠に確認済みになった
  週）も仮定付き（決定 D50-12）。循環の行は ``CIRCULAR_MT5_ROWS`` で名指しする（PR #510 の
  仮置き 8 = B）。
- D12-53 (b): 候補の規則がすべて同じ変換を与える週（両方冬・両方夏）は、証拠があっても
  仮定付き。
- 決定 D50-13 (b): 比べ相手の MT5 の週が仮定付き（循環ではない）でも比べを数え、確認済みに
  した週の根拠に「比べ相手の MT5 の週は仮定付き」と書く。

2024 年以降を開かない仕組み（ADR-0037・ADR-0046）:

- tick の CSV: ファイル名（日本時間の年月）が 2017-01〜2023-12 のものだけを、名前を見て
  選ぶ。範囲の外の名前のファイルは開かない。開いたファイルの行の時刻が 2024-01-01 00:00
  以降なら、その場で止める（``RawTimeOutOfRange``）。
- MT5 の 1 分足: 承認済みの研究用 snapshot（研究ポリシー 第 6 版の標準の組）を
  ``ParquetSnapshotStore.open_readable`` で開き、研究履歴（``RESEARCH_HISTORY``）で
  終わりが 2024-01-01T00:00Z 以前の partition でなければ、ファイルを開く前に止める
  （``require_research_partition``。前例 ``conversion_staleness_scan`` と同じ守り）。
  読む列は時刻と 4 値だけで、スプレッドの列は読まない。

出力は時刻・ずれの時間・件数・一致の割合・ハッシュだけで、価格の水準と価格の差は書かない
（D50 第5.2.1節）。生の tick と足は書き出さない。途中の記録は通貨ごとに作業の場所に書き、
止まっても済んだ通貨から続ける。

実行（作業木の根で。重いので ``nice`` を付ける）::

    nice -n 10 uv run --frozen python -m tools.survey.tick_time_table \\
        --csv-root /Users/sanchez/Desktop/Odyssey-TradingResearch/data/raw/oanda \\
        --snapshots /Users/sanchez/Desktop/Odyssey-TradingResearch/data/snapshots \\
        --work-dir .tmp_d50tick/work \\
        --table-out docs/design/time_rules/tick_time_rule_table_v1.yaml
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import re
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

import polars as pl

from odyssey_fx.app.config.time_rules import load_time_rule_table
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.application.quality_access_log import require_partition_read_allowed
from odyssey_fx.marketdata.domain.access import SEALED_RESEARCH_UNTIL, AccessClass
from odyssey_fx.marketdata.domain.series import PriceBasis
from odyssey_fx.marketdata.domain.snapshot import PartitionRecord, SnapshotManifest
from odyssey_fx.marketdata.domain.time_rule import TimeRuleMark, TimeRuleTable
from tools.survey import mt5_api_probe as probe
from tools.survey import mt5_time_survey as ts

__all__ = [
    "CloseReading",
    "Comparison",
    "Judgement",
    "MinuteBar",
    "RawTimeOutOfRange",
    "ScanRefused",
    "UnlistedConfirmedRow",
    "ShiftStat",
    "Week",
    "compare_week",
    "judge_week",
    "main",
    "read_close",
    "read_raw_ticks",
    "render_table",
    "require_research_partition",
    "rule_offset",
    "tick_files",
    "weeks",
]

#: tick の CSV のある 4 通貨（D50 第5.1節）。表が覆う通貨。
PAIRS: Final[tuple[str, ...]] = ("USDJPY", "EURJPY", "EURUSD", "GBPJPY")
#: 表が覆う期間（tick の CSV の生の時刻の暦日の半開区間）。研究期間の 2017〜2023 年（D50 第5.4節）。
COVERAGE_START: Final = date(2017, 1, 1)
COVERAGE_END: Final = date(2024, 1, 1)
#: 読んでよい tick の CSV のファイル名の年月（日本時間の 1 か月で 1 ファイル。FAQ 2191）。
FIRST_MONTH: Final = (2017, 1)
LAST_MONTH: Final = (2023, 12)
TICK_FILE: Final = re.compile(
    r"ticks_(?P<pair>[A-Z]{6})-oj5k_(?P<year>\d{4})-(?P<month>\d{2})\.csv"
)
#: 生の時刻の上限（これ以降の行が出たら止める）。研究期間の終わり（ADR-0037）。
RAW_LIMIT_MS: Final = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp() * 1000)

#: 候補の規則（MT5 の表 版 1 の標準と候補。前例の ``CURRENT_CANDIDATES``）。
CANDIDATES: Final[tuple[str, ...]] = ts.CURRENT_CANDIDATES
RULE_NAMES: Final[Mapping[str, str]] = {"US": "米国式", "EU": "欧州式"}
#: 仮定付きの週で記録する標準仮説（公式 FAQ 2190 の記載の記録。D12 §10.3。仮置き）。
ASSUMED_STANDARD: Final = "US"
#: 比べるずれの候補（前例の E1 と同じ）。
SHIFTS: Final[tuple[int, ...]] = probe.E1_SHIFTS_HOURS
EXACT_RATIO: Final = ts.E1_MATCH_RATIO
TOLERANCE_MINUTES: Final = ts.TOLERANCE_MINUTES
WEEKEND_GAP_MS: Final = ts.WEEKEND_GAP_HOURS * 3_600_000
NEW_YORK: Final = ts.NEW_YORK
LONDON: Final = ZoneInfo("Europe/London")
TOKYO: Final = ZoneInfo("Asia/Tokyo")
#: 差の中央値の単位（point）。価格の小数の桁（円の組 3 桁、ドルの組 5 桁。D12 付録 F-1・K-15）。
POINTS: Final[Mapping[str, Decimal]] = {
    "USDJPY": Decimal("0.001"),
    "EURJPY": Decimal("0.001"),
    "GBPJPY": Decimal("0.001"),
    "EURUSD": Decimal("0.00001"),
}
#  比べ相手の MT5 の 1 分足: 研究ポリシー 第 6 版の比較の前提の標準の組（``research_policy_v6.yaml`
# `）。
MT5_SNAPSHOTS: Final[Mapping[str, str]] = {
    "USDJPY": "ecaaf53fcdedbc1977184b390c36e2714c658829341eed3ec5d71588d3bfc622",
    "EURJPY": "db6cf465bcfd40ff250bdd70c254fbde3dd3c1c42d538f4b731456f21fc0380d",
    "GBPJPY": "455d1d38f924f2711aea51eebea7d5d8d24708505e64c7085c7b099333fa5188",
    "EURUSD": "4e6eb8d40df023685b6b0739bd202d132c97997de68e8d55f0b4114c89bb917b",
}
MT5_TABLE: Final = Path("docs/design/time_rules/time_rule_table_v1.yaml")
MT5_APPROVED: Final = Path("docs/design/time_rules/approved_time_rule_tables.yaml")
#: 途中の記録の形の版（変えたら古い記録を使わない）。
WORK_VERSION: Final = 3
CRITERIA: Final = (
    "判定条件 版 2 の読み替え（D50-12 の 5 回目の答え A）・比べ相手の扱い（D50-13 (b)）"
)
APPROVAL_DECISION: Final = "表の版の承認は人間（この表を置く PR の merge で確定。D50 第5.2.1節）"
APPROVAL_NOTE: Final = (
    "作業役が道具 tools/survey/tick_time_table.py の出力から作った案。人間の go"
    "（2026-12-18 23:47 JST「tick の表 go」）の範囲は、道具を走らせて証拠を集めるところまで"
)

#: 循環になる MT5 の表の行（PR #510 の仮置き 8 = B。2026-12-19 の人間の答え）。表の識別・版 →
#: 循環の行の番号。版 1 の確認済みの行は行 3 だけで、その根拠は配布 CSV との 4 値の完全一致。
#: 名指しの無い版の確認済みの行に出会ったら止める（``partner_of``）。
CIRCULAR_MT5_ROWS: Final[Mapping[tuple[str, int], frozenset[int]]] = {
    ("oanda_mt5_time_rules", 1): frozenset({3}),
}

LABEL_CONFIRMED: Final = "確認済み"
LABEL_ASSUMED: Final = "仮定付き"
PARTNER_ASSUMED: Final = "比べ相手の MT5 の週は仮定付き"

_MINUTE_MS: Final = 60_000
_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 86_400_000


class ScanRefused(RuntimeError):
    """読んではいけない入力（研究期間の外・封印の区分・承認の無い表）なので、開く前に止めた。"""


class RawTimeOutOfRange(ScanRefused):
    """tick の CSV の行の時刻が研究期間の外（2024-01-01 00:00 以降）。"""


class UnlistedConfirmedRow(ScanRefused):
    """比べ相手の MT5 の表の版に循環の名指しが無く、確認済みの行が循環かを決められない。"""


# --- 週と規則 ------------------------------------------------------------------------------


def rule_offset(rule: str, moment: datetime) -> int:
    """規則 ``rule`` の「tick の CSV の時刻 − UTC」（時間）。

    米国式はニューヨークの夏時間、欧州式は欧州の夏時間で +3、ほかは +2。
    """
    zone = {"US": NEW_YORK, "EU": LONDON}[rule]
    return 3 if moment.astimezone(zone).dst() else 2


@dataclass(frozen=True, slots=True)
class Week:
    """取引の 1 週（日曜のニューヨーク 17:00 の開場から金曜の 17:00 の閉場まで）。

    表の期間は tick の CSV の生の時刻の暦日の ``[sunday, sunday + 7)``。夏時間の切替は
    日曜の開場の前（週末の休場の中）なので、どの規則の変換も週の中で変わらない。
    """

    friday: date

    @property
    def sunday(self) -> date:
        return self.friday - timedelta(days=5)

    @property
    def close_utc(self) -> datetime:
        return ts._ny_17(datetime(self.friday.year, self.friday.month, self.friday.day))

    @property
    def raw_start_ms(self) -> int:
        return _date_ms(self.sunday)

    @property
    def raw_end_ms(self) -> int:
        return _date_ms(self.sunday + timedelta(days=7))

    def offsets(self) -> dict[str, int]:
        moment = self.close_utc - timedelta(minutes=1)
        return {rule: rule_offset(rule, moment) for rule in CANDIDATES}

    def discriminating(self) -> bool:
        """候補の規則で変換が違う週（米欧の間の週）か。"""
        return len(set(self.offsets().values())) > 1


def _date_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def weeks() -> list[Week]:
    """表が覆う期間の週（日曜が ``COVERAGE_START`` 以上 ``COVERAGE_END`` 未満）。"""
    out: list[Week] = []
    sunday = COVERAGE_START
    while sunday.weekday() != 6:
        sunday += timedelta(days=1)
    while sunday < COVERAGE_END:
        out.append(Week(sunday + timedelta(days=5)))
        sunday += timedelta(days=7)
    return out


# --- tick の CSV ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TickFile:
    pair: str
    year: int
    month: int
    path: Path

    @property
    def start_utc(self) -> datetime:
        return datetime(self.year, self.month, 1, tzinfo=TOKYO).astimezone(UTC)

    @property
    def end_utc(self) -> datetime:
        y, m = (self.year + 1, 1) if self.month == 12 else (self.year, self.month + 1)
        return datetime(y, m, 1, tzinfo=TOKYO).astimezone(UTC)


def tick_files(csv_root: Path, pair: str) -> tuple[list[TickFile], list[str]]:
    """通貨の tick の CSV のうち、名前が研究期間の年月のものを選ぶ（ファイルは開かない）。

    返り値の 2 つ目は、名前を見て読まなかったファイルの名前（研究期間の外・名前の形が違う）。
    """
    chosen: list[TickFile] = []
    skipped: list[str] = []
    folder = csv_root / pair
    if not folder.is_dir():
        return chosen, skipped
    for path in sorted(folder.iterdir()):
        m = TICK_FILE.fullmatch(path.name)
        if m is None or m["pair"] != pair:
            skipped.append(path.name)
            continue
        ym = (int(m["year"]), int(m["month"]))
        if not FIRST_MONTH <= ym <= LAST_MONTH:
            skipped.append(path.name)
            continue
        chosen.append(TickFile(pair, ym[0], ym[1], path))
    return chosen, skipped


def _day_ms(text: str, cache: dict[str, int]) -> int:
    value = cache.get(text)
    if value is None:
        if len(text) != 10 or text[4] != "." or text[7] != ".":
            raise ValueError(f"tick の日付の書式が違う: {text!r}")
        value = _date_ms(date(int(text[0:4]), int(text[5:7]), int(text[8:10])))
        cache[text] = value
    return value


def _time_ms(text: str) -> int:
    if len(text) != 12 or text[2] != ":" or text[5] != ":" or text[8] != ".":
        raise ValueError(f"tick の時刻の書式が違う: {text!r}")
    return (
        int(text[0:2]) * _HOUR_MS
        + int(text[3:5]) * _MINUTE_MS
        + int(text[6:8]) * 1000
        + int(text[9:12])
    )


def read_raw_ticks(path: Path, sha: Any) -> Iterator[tuple[int, str]]:
    """tick の CSV の行を（生の時刻のミリ秒, 売値の文字列）で返す。

    生の時刻は CSV の時刻をそのまま UTC の数と読んだ値。``sha`` は ``hashlib`` のハッシュの
    物で、読んだバイト列をすべて入れる。2024-01-01 00:00 以降の時刻の行が出たら止める。
    列の数が足りない行は飛ばす（前例 ``read_oanda_csv`` と同じ）。
    """
    cache: dict[str, int] = {}
    with path.open("rb") as f:
        header = f.readline()
        sha.update(header)
        for line in f:
            sha.update(line)
            cols = line.decode("utf-8").rstrip("\r\n").split("\t")
            if len(cols) < 4:
                continue
            raw = _day_ms(cols[0], cache) + _time_ms(cols[1])
            if raw >= RAW_LIMIT_MS:
                raise RawTimeOutOfRange(
                    f"{path.name}: 2024-01-01 00:00 以降の時刻の行がある。"
                    "読むのを止めた（ADR-0037）"
                )
            yield raw, cols[2]


@dataclass(slots=True)
class MinuteBar:
    """tick の売値で作る 1 分足（生の時刻の分）。価格は文字列のまま持ち、書き出さない。"""

    open: str
    high: str
    low: str
    close: str
    high_f: float
    low_f: float
    first_ms: int
    last_ms: int


def aggregate_minutes(
    ticks: Iterable[tuple[int, str]], into: dict[int, MinuteBar] | None = None
) -> dict[int, MinuteBar]:
    """tick を生の時刻の 1 分足にする（分の始めの秒 → 足）。tick の無い分は足を作らない。"""
    out: dict[int, MinuteBar] = {} if into is None else into
    for raw, bid in ticks:
        minute = raw // _MINUTE_MS * 60
        bar = out.get(minute)
        value = float(bid)
        if bar is None:
            out[minute] = MinuteBar(bid, bid, bid, bid, value, value, raw, raw)
            continue
        if value > bar.high_f:
            bar.high, bar.high_f = bid, value
        if value < bar.low_f:
            bar.low, bar.low_f = bid, value
        bar.close = bid
        if raw < bar.first_ms:
            bar.first_ms = raw
        if raw >= bar.last_ms:
            bar.last_ms = raw
    return out


# --- 閉場の読み（C1・C2-a・C3） -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CloseReading:
    """週の金曜の閉場の読み（時刻だけ）。"""

    readable: bool
    reason: str = ""
    last_tick_raw: str | None = None
    offset_h: int | None = None
    residual_min: float | None = None
    rules: tuple[str, ...] = ()


def read_close(
    week: Week,
    minute_keys: Sequence[int],
    bars: Mapping[int, MinuteBar],
    coverage: Sequence[tuple[int, int]],
) -> CloseReading:
    """週の最後の tick（生の時刻）を、ニューヨーク 17:00 の閉場と比べて時間に丸める。

    C1 により日曜の開場は使わない。``minute_keys`` は足のある分（秒）の昇順。``coverage`` は
    ファイルが覆う UTC のミリ秒の区間（日本時間の月）。最後の tick の後に 24 時間以上 tick が
    無いこと（週末の休場）を確かめる。次の tick が同じファイルに無いとき（通貨の最後のファイルの
    終わり、または途中のファイルの終わり）は、ファイルの覆う区間が最後の tick の後 24 時間以上
    続くことでも確かめる（生の時刻は UTC より 2〜3 時間進むので、最後の tick の UTC は生の時刻
    − 2 時間以前、次の tick の UTC は生の時刻 − 3 時間以後）。
    """
    lo = bisect.bisect_left(minute_keys, week.raw_start_ms // 1000)
    hi = bisect.bisect_left(minute_keys, week.raw_end_ms // 1000)
    if lo >= hi:
        return CloseReading(False, "no_ticks")
    last_ms = bars[minute_keys[hi - 1]].last_ms
    raw_text = datetime.fromtimestamp(last_ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")
    # 次の tick が同じファイルの中にあれば、その tick までの間で休場を確かめる。次の tick が無いか、
    # 別のファイル（ファイルの覆う区間の後）にあれば、最後の tick のファイルが、その後 24 時間以上を
    # 覆うことで確かめる（ファイルの終わりを閉場として読まない）。
    utc_upper = last_ms - 2 * _HOUR_MS
    span = next((s for s in coverage if s[0] <= utc_upper < s[1]), None)
    next_ms = bars[minute_keys[hi]].first_ms if hi < len(minute_keys) else None
    if next_ms is not None and span is not None and next_ms - 3 * _HOUR_MS < span[1]:
        gap_ok = next_ms - last_ms >= WEEKEND_GAP_MS
    else:
        no_tick_soon = next_ms is None or next_ms - last_ms >= WEEKEND_GAP_MS
        gap_ok = no_tick_soon and span is not None and span[1] - utc_upper >= WEEKEND_GAP_MS
    if not gap_ok:
        return CloseReading(False, "no_weekend_gap", raw_text)
    close_d = (last_ms / 1000 - week.close_utc.timestamp()) / 3600
    h = round(close_d)
    residual = round((close_d - h) * 60, 1)
    if abs(residual) > TOLERANCE_MINUTES:
        return CloseReading(False, "boundary_blurred", raw_text, h, residual)
    offsets = week.offsets()
    rules = tuple(r for r in CANDIDATES if offsets[r] == h)
    if not rules:
        return CloseReading(False, "no_rule_matches", raw_text, h, residual)
    return CloseReading(True, "", raw_text, h, residual, rules)


# --- MT5 の 1 分足との比べ（C7・C2-b） -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShiftStat:
    shift_hours: int
    compared: int
    exact: int
    median_abs_close_diff_points: float | None


@dataclass(frozen=True, slots=True)
class Comparison:
    """MT5 の 1 分足との売値の比べの読み。"""

    evidence: str  # exact / diff_only / none / ambiguous
    shift_hours: int | None
    exact_ratio: float | None
    stats: tuple[ShiftStat, ...]


Ohlc = tuple[Decimal, Decimal, Decimal, Decimal]


def compare_week(
    tick_bars: Mapping[int, Ohlc], mt5_bars: Mapping[int, Ohlc], point: Decimal
) -> Comparison:
    """ずれ k ごとに、tick の生の時刻 − k 時間の分と MT5 の UTC の分を並べて比べる。

    価格は返さない（比べた足の数・4 値の完全一致の数・終値の差の中央値（point）だけ）。
    """
    stats: list[ShiftStat] = []
    for k in SHIFTS:
        diffs: list[Decimal] = []
        exact = 0
        for t, tb in tick_bars.items():
            m = mt5_bars.get(t - k * 3600)
            if m is None:
                continue
            if tb == m:
                exact += 1
            diffs.append(abs(tb[3] - m[3]))
        diffs.sort()
        med = float(diffs[len(diffs) // 2] / point) if diffs else None
        stats.append(ShiftStat(k, len(diffs), exact, None if med is None else round(med, 1)))
    usable = [s for s in stats if s.compared]
    if not usable:
        return Comparison("none", None, None, tuple(stats))
    hits = [s for s in usable if s.exact / s.compared >= EXACT_RATIO]
    if hits:
        if len(hits) > 1:
            return Comparison("ambiguous", None, None, tuple(stats))
        best = hits[0]
        return Comparison(
            "exact", best.shift_hours, round(best.exact / best.compared, 3), tuple(stats)
        )
    ranked = sorted(
        (s for s in usable if s.median_abs_close_diff_points is not None),
        key=lambda s: s.median_abs_close_diff_points or 0.0,
    )
    if (
        len(ranked) >= 2
        and ranked[0].median_abs_close_diff_points == ranked[1].median_abs_close_diff_points
    ):
        return Comparison("ambiguous", None, None, tuple(stats))
    best_exact = max(usable, key=lambda s: s.exact / s.compared)
    return Comparison(
        "diff_only",
        ranked[0].shift_hours,
        round(best_exact.exact / best_exact.compared, 3),
        tuple(stats),
    )


# --- 判定 -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Partner:
    """比べ相手の MT5 の週（MT5 の表 版 1 の行）。"""

    row: int
    mark: str
    standard_offset: int
    circular: bool


@dataclass(frozen=True, slots=True)
class WeekObservation:
    """tick の CSV のある週の観測（時刻・件数・ずれだけ）。"""

    pair: str
    friday: str
    tick_minutes: int
    close: CloseReading
    comparison: Comparison
    partner: Partner


@dataclass(frozen=True, slots=True)
class Judgement:
    pair: str
    friday: str
    status: str
    mark: str
    rule: str | None
    offset: int
    candidate_offsets: tuple[int, ...]
    reason: str
    partner_assumed: bool = False
    observation: WeekObservation | None = None
    detail: tuple[str, ...] = field(default_factory=tuple)


def _assumed(
    week: Week, pair: str, reason: str, obs: WeekObservation | None, detail: Sequence[str] = ()
) -> Judgement:
    offsets = week.offsets()
    standard = offsets[ASSUMED_STANDARD]
    others = tuple(
        sorted({v for r, v in offsets.items() if r != ASSUMED_STANDARD and v != standard})
    )
    mark = TimeRuleMark.ASSUMED_DIFFERS if others else TimeRuleMark.ASSUMED_SAME
    return Judgement(
        pair,
        week.friday.isoformat(),
        LABEL_ASSUMED,
        mark.value,
        None,
        standard,
        others,
        reason,
        observation=obs,
        detail=tuple(detail),
    )


def judge_week(
    week: Week,
    pair: str,
    obs: WeekObservation | None,
    controls: Sequence[CloseReading],
) -> Judgement:
    """1 つの通貨・1 つの週を「確認済み / 仮定付き」に分ける（区分はこの 2 つだけ）。"""
    if obs is None:
        return _assumed(
            week, pair, "C8 (i) 比較材料なし（その週の tick の CSV が手元に無い）", None
        )
    if not week.discriminating():
        return _assumed(
            week, pair, "D12-53 (b) 候補（米国式・欧州式）が同じ変換を与える週（判別できない）", obs
        )
    if obs.partner.circular:
        return _assumed(
            week,
            pair,
            "C8 循環（比べ相手の MT5 の週は、配布 CSV との一致を根拠に確認済みになった週）",
            obs,
        )
    offsets = week.offsets()
    close, comp = obs.close, obs.comparison
    detail: list[str] = []
    c3 = bool(controls) and all(c.readable and c.offset_h == 2 for c in controls)
    close_rule = close.rules[0] if close.readable and len(close.rules) == 1 else None
    c7 = (
        close_rule is not None
        and comp.shift_hours is not None
        and comp.shift_hours == offsets[close_rule]
    )
    c2a = close_rule is not None and c3 and c7
    exact_rules = (
        [r for r in CANDIDATES if offsets[r] == comp.shift_hours]
        if comp.evidence == "exact"
        else []
    )
    c2b = len(exact_rules) == 1
    if not c2a and not c2b:
        if not close.readable:
            detail.append(f"金曜の閉場が読めない（{close.reason}）")
        if close_rule is not None and not c3:
            detail.append("C3 冬の週の対照が +2 時間で読めない、または無い")
        if close_rule is not None and not c7:
            detail.append(f"C7 売値の比べが閉場の規則のずれを示さない（{comp.evidence}）")
        if comp.evidence in ("none", "ambiguous"):
            detail.append(f"C8 売値の比べが{'無い' if comp.evidence == 'none' else '判別できない'}")
        return _assumed(week, pair, "C2-a・C2-b のどちらも満たさない", obs, detail)
    rule = close_rule if c2a else exact_rules[0]
    assert rule is not None  # noqa: S101 - c2a か c2b のどちらかが真
    conflicts: list[str] = []
    if c2b and exact_rules[0] != rule:
        conflicts.append(f"4 値の完全一致 {comp.shift_hours:+d} h")
    if close.readable and close.offset_h != offsets[rule]:
        conflicts.append(f"金曜の閉場 {close.offset_h:+d} h")
    if comp.shift_hours is not None and comp.shift_hours != offsets[rule]:
        conflicts.append(f"売値の比べ {comp.shift_hours:+d} h")
    if conflicts:
        return _assumed(
            week, pair, "C4・C7 判別材料が食い違う: " + "; ".join(conflicts), obs, detail
        )
    grounds = []
    if c2a:
        grounds.append("C2-a（金曜の閉場・C3 の対照・C7 の売値の比べ）")
    if c2b:
        grounds.append("C2-b（MT5 の 1 分足との 4 値の完全一致）")
    return Judgement(
        pair,
        week.friday.isoformat(),
        LABEL_CONFIRMED,
        TimeRuleMark.CONFIRMED.value,
        rule,
        offsets[rule],
        (),
        "・".join(grounds),
        partner_assumed=obs.partner.mark != TimeRuleMark.CONFIRMED.value,
        observation=obs,
    )


# --- MT5 の 1 分足（比べ相手） ---------------------------------------------------------------


def require_research_partition(record: PartitionRecord) -> None:
    """研究履歴の、終わりが 2024-01-01T00:00Z 以前の partition でなければ、開く前に止める。"""
    partition = record.partition_id
    if partition.access_class is not AccessClass.RESEARCH_HISTORY:
        raise ScanRefused(f"{partition} は {partition.access_class.value}。研究履歴だけを読む")
    if SEALED_RESEARCH_UNTIL < record.interval.end:
        raise ScanRefused(
            f"{partition} の終わり {record.interval.end} が {SEALED_RESEARCH_UNTIL} より後。"
            "2024 年以降は開かない（ADR-0037）"
        )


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


MinuteReader = Callable[[str, Sequence[tuple[int, int]]], dict[int, Ohlc]]


def snapshot_reader(snapshots_root: Path, mt5_table: TimeRuleTable) -> MinuteReader:
    """承認済みの研究用 snapshot の 1 分足を、指定の UTC の区間（秒）だけ読む口。"""
    store = ParquetSnapshotStore(root=snapshots_root)

    def read(pair: str, windows: Sequence[tuple[int, int]]) -> dict[int, Ohlc]:
        snapshot_id = MT5_SNAPSHOTS[pair]
        snap = store.open_readable(snapshot_id)
        mt5 = snap.manifest.conversion.mt5
        if mt5 is None or mt5.time_rule_table.variant.value != "standard":
            raise ScanRefused(f"{snapshot_id} は MT5 の表の標準の組の snapshot ではない")
        if mt5.time_rule_table.sha256 != mt5_table.sha256:
            raise ScanRefused(f"{snapshot_id} の時刻の規則の表が承認済みの MT5 の表と違う")
        record = _minute_record(snap.manifest, pair)
        require_research_partition(record)
        require_partition_read_allowed(record.partition_id, None, snapshot_id)
        path = store.partition_file(snapshot_id, record.partition_id)
        cond: pl.Expr | None = None
        for lo, hi in windows:
            part = (pl.col("bar_start") >= _iso(lo)) & (pl.col("bar_start") < _iso(hi))
            cond = part if cond is None else cond | part
        if cond is None:
            return {}
        frame = (
            pl.scan_parquet(path)
            .select("bar_start", "open", "high", "low", "close")
            .filter(cond)
            .collect()
        )
        out: dict[int, Ohlc] = {}
        for start, o, h, low, c in frame.iter_rows():
            t = int(datetime.fromisoformat(str(start).replace("Z", "+00:00")).timestamp())
            out[t] = (Decimal(o), Decimal(h), Decimal(low), Decimal(c))
        return out

    return read


def _iso(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def partner_of(
    mt5_table: TimeRuleTable,
    pair: str,
    week: Week,
    circular_rows: Mapping[tuple[str, int], frozenset[int]] = CIRCULAR_MT5_ROWS,
) -> Partner:
    """週の比べ相手の MT5 の行（月曜〜金曜で同じ行であること）。

    循環は、比べ相手の行が確認済みで、その行が ``circular_rows`` に名指しされているとき
    （決定 D50-12。見分け方は PR #510 の仮置き 8 = B）。名指しは表の識別・版ごとで、その版の
    確認済みの行をすべて見たうえで書く。名指しの無い版の確認済みの行に出会ったら、循環かどうかを
    決めずに止める（``UnlistedConfirmedRow``）。根拠の欄の文の語では見分けない。
    """
    rows = {mt5_table.row_for(pair, week.friday - timedelta(days=d)) for d in range(5)}
    if len(rows) != 1 or None in rows:
        raise ScanRefused(f"{pair} {week.friday} の週が MT5 の表の 1 つの行に収まらない")
    row = next(iter(rows))
    assert row is not None  # noqa: S101 - 上で None を除いた
    circular = False
    if row.mark is TimeRuleMark.CONFIRMED:
        listed = circular_rows.get((mt5_table.table_id, mt5_table.version))
        if listed is None:
            raise UnlistedConfirmedRow(
                f"比べ相手の MT5 の表 {mt5_table.table_id} 版 {mt5_table.version} の確認済みの行"
                f" {row.row}（{pair} {week.friday} の週）は、この版の循環の名指し"
                "（CIRCULAR_MT5_ROWS）が無いので、循環かどうかを決められない。止めた。"
                "その版の確認済みの行の根拠を人間に見てもらい、名指しを足してから走らせ直す"
                "（PR #510 の仮置き 8）"
            )
        circular = row.row in listed
    return Partner(row.row, row.mark.value, row.standard_offset_hours, circular)


# --- 通貨ごとの観測（途中の記録） ----------------------------------------------------------


def observe_pair(
    pair: str,
    files: Sequence[TickFile],
    reader: MinuteReader,
    mt5_table: TimeRuleTable,
    log: Callable[[str], None] = lambda _m: None,
) -> dict[str, Any]:
    """1 通貨の tick の CSV を全部読み、tick のある週の観測を作る（価格は返さない）。"""
    bars: dict[int, MinuteBar] = {}
    inputs: list[dict[str, Any]] = []
    for tf in files:
        sha = hashlib.sha256()
        before = len(bars)
        aggregate_minutes(read_raw_ticks(tf.path, sha), bars)
        inputs.append(
            {
                "file": tf.path.name,
                "sha256": sha.hexdigest(),
                "minutes": len(bars) - before,
                "jst_month": f"{tf.year:04d}-{tf.month:02d}",
            }
        )
        log(f"{pair} {tf.path.name}: 読んだ（分 {len(bars) - before}）")
    keys = sorted(bars)
    coverage = sorted(
        (int(tf.start_utc.timestamp() * 1000), int(tf.end_utc.timestamp() * 1000)) for tf in files
    )
    merged: list[tuple[int, int]] = []
    for lo, hi in coverage:
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    data_weeks: list[Week] = []
    for w in weeks():
        lo = bisect.bisect_left(keys, w.raw_start_ms // 1000)
        hi = bisect.bisect_left(keys, w.raw_end_ms // 1000)
        if lo < hi:
            data_weeks.append(w)
    windows = [
        (w.raw_start_ms // 1000 - 6 * 3600, w.raw_end_ms // 1000 + 6 * 3600) for w in data_weeks
    ]
    # tick の無い通貨は MT5 の snapshot を開かない。
    mt5 = reader(pair, windows) if windows else {}
    out_weeks: list[dict[str, Any]] = []
    for w in data_weeks:
        lo = bisect.bisect_left(keys, w.raw_start_ms // 1000)
        hi = bisect.bisect_left(keys, w.raw_end_ms // 1000)
        week_bars: dict[int, Ohlc] = {}
        for k in keys[lo:hi]:
            b = bars[k]
            week_bars[k] = (Decimal(b.open), Decimal(b.high), Decimal(b.low), Decimal(b.close))
        obs = WeekObservation(
            pair,
            w.friday.isoformat(),
            hi - lo,
            read_close(w, keys, bars, merged),
            _without_differences(compare_week(week_bars, mt5, POINTS[pair])),
            partner_of(mt5_table, pair, w),
        )
        out_weeks.append(asdict(obs))
    return {"work_version": WORK_VERSION, "pair": pair, "inputs": inputs, "weeks": out_weeks}


def _without_differences(comp: Comparison) -> Comparison:
    """記録には差の中央値を残さない（ずれの時間・一致の割合・件数だけ。D50 第5.2.1節）。"""
    return replace(
        comp,
        stats=tuple(replace(s, median_abs_close_diff_points=None) for s in comp.stats),
    )


def _obs_from(payload: Mapping[str, Any]) -> WeekObservation:
    c = payload["close"]
    comp = payload["comparison"]
    return WeekObservation(
        payload["pair"],
        payload["friday"],
        payload["tick_minutes"],
        CloseReading(
            c["readable"],
            c["reason"],
            c["last_tick_raw"],
            c["offset_h"],
            c["residual_min"],
            tuple(c["rules"]),
        ),
        Comparison(
            comp["evidence"],
            comp["shift_hours"],
            comp["exact_ratio"],
            tuple(ShiftStat(**s) for s in comp["stats"]),
        ),
        Partner(**payload["partner"]),
    )


def judge_all(observations: Mapping[str, Mapping[str, Any]]) -> list[Judgement]:
    """全通貨 × 全週の判定。C3 の対照は同じ通貨・同じ年の、tick のある両方冬の週の全部。"""
    out: list[Judgement] = []
    all_weeks = weeks()
    winter = [w for w in all_weeks if set(w.offsets().values()) == {2}]
    for pair in PAIRS:
        payload = observations.get(pair, {"weeks": []})
        by_friday = {o.friday: o for o in (_obs_from(p) for p in payload["weeks"])}
        for w in all_weeks:
            obs = by_friday.get(w.friday.isoformat())
            controls = [
                by_friday[c.friday.isoformat()].close
                for c in winter
                if c.friday.year == w.friday.year and c.friday.isoformat() in by_friday
            ]
            out.append(judge_week(w, pair, obs, controls))
    return out


# --- 表の書き出し ----------------------------------------------------------------------------


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _observed_text(j: Judgement) -> dict[str, str]:
    obs = j.observation
    if obs is None:
        return {
            "discriminating": "なし（tick の CSV が手元に無い。C8 (i)）",
            "opening_position": "使わない（C1）",
            "price_auxiliary": "なし",
            "comparison_partner": "比べていない",
        }
    c = obs.close
    if c.readable or c.offset_h is not None:
        close = (
            f"金曜の閉場 {c.offset_h:+d} h（残り {c.residual_min} 分、"
            f"最後の tick の生の時刻 {c.last_tick_raw}）"
        )
        if not c.readable:
            close += f"、読めない（{c.reason}）"
    else:
        close = f"金曜の閉場は読めない（{c.reason}）"
    comp = obs.comparison
    if comp.evidence == "exact":
        cmp_text = f"MT5 の 1 分足と 4 値の完全一致 {comp.shift_hours:+d} h（{comp.exact_ratio}）"
    elif comp.evidence == "diff_only":
        cmp_text = (
            f"MT5 の 1 分足と完全一致は最大 {comp.exact_ratio}、終値の差の中央値が最小のずれ"
            f" {comp.shift_hours:+d} h"
        )
    elif comp.evidence == "ambiguous":
        cmp_text = "MT5 の 1 分足との比べは判別できない（C8 (iii)）"
    else:
        cmp_text = "MT5 の 1 分足と比べられない（重なる足なし。C8 (ii)）"
    stats = ", ".join(
        f"{s.shift_hours:+d} h: {s.exact}/{s.compared}" for s in comp.stats if s.compared
    )
    p = obs.partner
    partner = (
        f"MT5 の表 版 1 の行 {p.row}（{p.mark}、標準の変換 +{p.standard_offset} h）"
        + ("。循環（配布 CSV との一致が確認済みの根拠）" if p.circular else "")
        + (f"。{PARTNER_ASSUMED}" if j.partner_assumed else "")
    )
    return {
        "discriminating": f"{close}; {cmp_text}",
        "opening_position": "使わない（C1）",
        "price_auxiliary": (f"ずれごとの 4 値の完全一致の足/比べた足: {stats or 'なし'}"),
        "comparison_partner": partner,
    }


def _merge_periods(fridays: Sequence[date]) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    for f in sorted(fridays):
        start = f - timedelta(days=5)
        end = min(start + timedelta(days=7), COVERAGE_END)
        if out and out[-1][1] == start:
            out[-1] = (out[-1][0], end)
        else:
            out.append((start, end))
    return out


def render_table(judgements: Sequence[Judgement], header: Sequence[str]) -> str:
    """判定から表の案（YAML の本文）を作る。決定論的（同じ入力から同じバイト列）。"""
    rows: list[dict[str, Any]] = []
    # tick の CSV のある週は通貨 × 週ごとに 1 行（週ごとの根拠）。
    for j in judgements:
        if j.observation is None:
            continue
        rows.append({"pairs": [j.pair], "judgements": [j], "kind": "week"})
    # tick の CSV の無い週は、区分・変換が同じものを、同じ期間の通貨どうしでまとめる。
    groups: dict[tuple[str, int, tuple[int, ...]], dict[str, list[date]]] = {}
    for j in judgements:
        if j.observation is not None:
            continue
        key = (j.mark, j.offset, j.candidate_offsets)
        groups.setdefault(key, {}).setdefault(j.pair, []).append(date.fromisoformat(j.friday))
    for key, by_pair in groups.items():
        by_periods: dict[tuple[tuple[date, date], ...], list[str]] = {}
        for pair, fridays in by_pair.items():
            by_periods.setdefault(tuple(_merge_periods(fridays)), []).append(pair)
        for spans, pairs in by_periods.items():
            rows.append(
                {
                    "pairs": sorted(pairs, key=PAIRS.index),
                    "periods": spans,
                    "key": key,
                    "kind": "none",
                }
            )

    def first(row: dict[str, Any]) -> tuple[date, int]:
        if row["kind"] == "week":
            j = row["judgements"][0]
            return date.fromisoformat(j.friday) - timedelta(days=5), PAIRS.index(j.pair)
        return row["periods"][0][0], PAIRS.index(row["pairs"][0])

    rows.sort(key=first)
    lines = list(header)
    lines += [
        "",
        "schema_version: 1",
        "",
        "id: oanda_tick_csv_time_rules",
        "version: 1",
        "judgment_criteria_version: 2  # MT5 の表の判定条件 版 2 の読み替え（D50-12・D50-13）",
        f"source_section: {_q('D50 第5.2.1節（tick の CSV 用の時刻の規則の表の作り方）')}",
        "approval:",
        f"  decisions: [{_q(APPROVAL_DECISION)}]",
        f"  note: {_q(APPROVAL_NOTE)}",
        f"conversion_definition: {_q('tick の CSV の時刻 − UTC（時間）')}",
        f"lookup_key: {_q('tick の CSV の生の時刻の暦日')}",
        "coverage:",
        f"  pairs: [{', '.join(PAIRS)}]",
        f"  from: {COVERAGE_START.isoformat()}",
        f"  to: {COVERAGE_END.isoformat()}",
        "marks:",
        f"  confirmed: {_q('確認済み')}",
        f"  assumed_same: {_q('仮定付き（候補の間で変換が同じ）')}",
        f"  assumed_differs: {_q('仮定付き（候補の間で変換が違う）')}",
        "",
        "rows:",
    ]
    for n, row in enumerate(rows, start=1):
        if row["kind"] == "week":
            j = row["judgements"][0]
            fri = date.fromisoformat(j.friday)
            periods = _merge_periods([fri])
            kind = (
                "米欧の間"
                if Week(fri).discriminating()
                else "両方冬"
                if j.offset == 2
                else "両方夏"
            )
            label = f"{j.pair} × {periods[0][0].isoformat()} の週（{kind}。tick の CSV あり）"
            evidence = _observed_text(j)
            evidence["judgement"] = j.reason + ("。" + "。".join(j.detail) if j.detail else "")
            minutes = j.observation.tick_minutes if j.observation else 0
            observed = f"{periods[0][0].isoformat()} の週（tick のある分 {minutes}）"
            extension = (
                "なし（その週だけ）"
                if j.status == LABEL_CONFIRMED
                else "観察した週の中で、標準仮説を当てる（確かめていない）"
            )
            mark, status, offset, cands = j.mark, j.status, j.offset, j.candidate_offsets
            std_name = RULE_NAMES[j.rule] if j.rule else _std_name(fri, offset)
        else:
            mark, offset, cands = row["key"]
            status = LABEL_ASSUMED
            periods = list(row["periods"])
            first_fri = periods[0][0] + timedelta(days=5)
            kind = (
                "米欧の間"
                if Week(first_fri).discriminating()
                else "両方冬"
                if offset == 2
                else "両方夏"
            )
            label = f"{'・'.join(row['pairs'])} × tick の CSV の無い{kind}の週"
            evidence = _observed_text(
                Judgement(
                    row["pairs"][0], first_fri.isoformat(), status, mark, None, offset, cands, ""
                )
            )
            evidence["judgement"] = "C8 (i) 比較材料なし（その週の tick の CSV が手元に無い）"
            observed = "なし"
            extension = (
                "観察していない週・通貨（標準仮説は FAQ 2190 の記載の記録による。確かめていない）"
            )
            std_name = _std_name(first_fri, offset)
        lines.append(f"  - row: {n}")
        lines.append(f"    pairs: [{', '.join(row['pairs'])}]")
        lines.append(f"    label: {_q(label)}")
        lines.append("    periods:")
        for lo, hi in periods:
            lines.append(f"      - {{from: {lo.isoformat()}, to: {hi.isoformat()}}}")
        lines.append(f"    status: {status}")
        lines.append(f"    mark: {mark}")
        lines.append(f"    standard: {{name: {std_name}, offset_hours: {offset}}}")
        if cands:
            lines.append("    candidates:")
            for c in cands:
                lines.append(f"      - {{name: {_cand_name(offset, c)}, offset_hours: {c}}}")
        else:
            lines.append("    candidates: []")
        lines.append("    evidence:")
        for k in (
            "discriminating",
            "opening_position",
            "price_auxiliary",
            "comparison_partner",
            "judgement",
        ):
            lines.append(f"      {k}: {_q(evidence[k])}")
        lines.append(f"    observed_scope: {_q(observed)}")
        lines.append(f"    extension_assumption: {_q(extension)}")
        lines.append(f"    decision: {_q(CRITERIA + '。表の版の承認は人間')}")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def _std_name(friday: date, offset: int) -> str:
    w = Week(friday)
    if w.discriminating():
        return RULE_NAMES[ASSUMED_STANDARD]
    return "両方冬（米国式・欧州式とも同じ）" if offset == 2 else "両方夏（米国式・欧州式とも同じ）"


def _cand_name(standard: int, candidate: int) -> str:
    return "欧州式" if candidate == 2 and standard == 3 else "米国式"


# --- 件数 -----------------------------------------------------------------------------------


def counts(judgements: Sequence[Judgement]) -> dict[str, Any]:
    """通貨 × 年の確認済み・仮定付きの週の件数（成績ではない数）。"""
    table: dict[str, dict[str, dict[str, int]]] = {}
    for j in judgements:
        year = date.fromisoformat(j.friday).year
        if year > COVERAGE_END.year - 1:
            year = COVERAGE_END.year - 1
        cell = table.setdefault(j.pair, {}).setdefault(
            str(year),
            {
                "confirmed": 0,
                "confirmed_partner_assumed": 0,
                "assumed": 0,
                "assumed_with_ticks": 0,
                "discriminating_weeks": 0,
            },
        )
        if j.status == LABEL_CONFIRMED:
            cell["confirmed"] += 1
            cell["confirmed_partner_assumed"] += int(j.partner_assumed)
        else:
            cell["assumed"] += 1
            cell["assumed_with_ticks"] += int(j.observation is not None)
        cell["discriminating_weeks"] += int(Week(date.fromisoformat(j.friday)).discriminating())
    return table


# --- CLI ------------------------------------------------------------------------------------


def _header(inputs: Mapping[str, Any]) -> list[str]:
    lines = [
        "# tick の CSV 用の時刻の規則の表 版 1 の案",
        "# （OANDA 配布の tick の CSV。4 通貨 × 2017-01-01〜2023-12-31）",
        "#",
        "# 作り方: D50 第5.2.1節（決定 D50-11 の 5 回目の答え B）。判定条件は、MT5 の",
        "# 時刻の規則の表の判定条件 版 2（D12 §11.7.9）を tick の CSV に読み替えたもの",
        "# （決定 D50-12 の 5 回目の答え A）と、比べ相手の MT5 の週が仮定付きのときの扱い",
        "# （決定 D50-13 (b)）。",
        "# 道具 tools/survey/tick_time_table.py が手元のファイルだけを読んで書いた",
        "# （ネットにつながない・追加の取得をしない）。このファイルは道具の出力そのもので、",
        "# 手で直さない（直すときは道具を直して作り直し、別の版にする）。",
        "#",
        "# このファイルのバイト列の SHA-256 を、tick の CSV 用の表の承認済みの一覧",
        "# （approved_time_rule_tables_tick.yaml）とデータ配置の決定記録（ADR-0013）に書く。",
        "# 1 バイトでも変えたら別の版。",
        "#",
        "# 読み方（MT5 の表 版 1 と同じ形）:",
        "# - 変換 offset_hours は「tick の CSV の時刻 − UTC」の時間数。",
        "#   UTC = tick の CSV の時刻 − offset_hours。",
        "# - 期間 periods は tick の CSV の生の時刻の暦日の半開区間 [from, to)。",
        "#   境目は日曜（週末の休場の中）。",
        "# - 確認済みの行は、その週・その通貨だけ（C5）。仮定付きの行の標準仮説は米国式",
        "#   （FAQ 2190 の記載の記録。D12 §10.3）で、確かめた結果ではない。",
        "# - 幅の表に tick を使うのは、確認済みの週と、仮定付き（候補の間で変換が同じ。両方冬・",
        "#   両方夏）の週だけ。仮定付き（候補の間で変換が違う）の週の tick は使わず、スプレッドの",
        "#   列（補正つき）で代える（D50 第5.2.1節・第5.3節。決定 D50-11 の 5 回目の答え B）。",
        "# - 「比べ相手の MT5 の週は仮定付き」の印のある確認済みの週は、比べ相手の時刻に",
        "#   独立の根拠が無く、確かめた強さは前例より弱い（決定 D50-13 (b)）。",
        "# - 価格の水準と価格の差は書いていない（ずれの時間・件数・一致の割合・時刻だけ）。",
        "#   2024 年以降は読んでいない。",
        "#",
        "# 道具の版は、この表を置いた commit の tools/survey/tick_time_table.py。",
        f"# 比べ相手の MT5 の表: {MT5_TABLE}",
        f"#   （SHA-256 {inputs['mt5_table_sha256']}）",
    ]
    for pair in PAIRS:
        lines.append(f"# 比べ相手の MT5 の 1 分足（{pair}）: snapshot {MT5_SNAPSHOTS[pair]}")
    for pair in PAIRS:
        for item in inputs["tick_files"].get(pair, []):
            lines.append(f"# 入力の tick の CSV: {pair}/{item['file']}")
            lines.append(f"#   （SHA-256 {item['sha256']}）")
    return lines


def counts_markdown(table: Mapping[str, Mapping[str, Mapping[str, int]]]) -> str:
    lines = [
        "| 通貨 | 年 | 確認済み | うち比べ相手が仮定付き | 仮定付き | うち tick あり"
        " | 米欧の間の週 |",
        "|---|---|---|---|---|---|---|",
    ]
    for pair in PAIRS:
        for year, c in sorted(table.get(pair, {}).items()):
            lines.append(
                f"| {pair} | {year} | {c['confirmed']} | {c['confirmed_partner_assumed']} | "
                f"{c['assumed']} | {c['assumed_with_ticks']} | {c['discriminating_weeks']} |"
            )
    return "\n".join(lines) + "\n"


def _file_sha256(path: Path) -> str:
    """ファイルのバイト列の SHA-256（中身は解釈しない）。"""
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def run(
    csv_root: Path,
    work_dir: Path,
    table_out: Path,
    reader_factory: Callable[[TimeRuleTable], MinuteReader],
    repo_root: Path = Path("."),
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """通貨ごとに観測を作り（済んだ通貨は途中の記録から読む）、判定して表の案と件数を書く。"""
    mt5_table = load_time_rule_table(repo_root / MT5_TABLE, repo_root / MT5_APPROVED)
    reader = reader_factory(mt5_table)
    work_dir.mkdir(parents=True, exist_ok=True)
    observations: dict[str, dict[str, Any]] = {}
    skipped: dict[str, list[str]] = {}
    for pair in PAIRS:
        files, skipped[pair] = tick_files(csv_root, pair)
        ckpt = work_dir / f"obs_{pair}.json"
        names = [tf.path.name for tf in files]
        partner = {"mt5_table_sha256": mt5_table.sha256, "mt5_snapshot": MT5_SNAPSHOTS[pair]}
        if ckpt.is_file():
            payload = json.loads(ckpt.read_text(encoding="utf-8"))
            # 途中の記録は、形の版・比べ相手・入力のファイルの名前と中身（SHA-256）が
            # 今と同じときだけ使う。
            if (
                payload.get("work_version") == WORK_VERSION
                and payload.get("partner") == partner
                and [i["file"] for i in payload["inputs"]] == names
                and [i["sha256"] for i in payload["inputs"]]
                == [_file_sha256(f.path) for f in files]
            ):
                log(f"{pair}: 途中の記録を使う（{ckpt}）")
                observations[pair] = payload
                continue
        payload = observe_pair(pair, files, reader, mt5_table, log)
        payload["partner"] = partner
        tmp = ckpt.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(ckpt)
        observations[pair] = payload
    judgements = judge_all(observations)
    inputs = {
        "mt5_table_sha256": mt5_table.sha256,
        "tick_files": {p: observations[p]["inputs"] for p in PAIRS},
    }
    text = render_table(judgements, _header(inputs))
    if table_out.exists() and table_out.read_text(encoding="utf-8") != text:
        # 表の版は 1 バイトでも変えたら別の版（D12-48）。既にある表を黙って書き換えない。
        raise ScanRefused(
            f"{table_out} は既にあり、中身が違う。別の版のファイル名にするか、"
            "消してから作り直す（書き換えない）"
        )
    table_out.parent.mkdir(parents=True, exist_ok=True)
    table_out.write_text(text, encoding="utf-8")
    table = counts(judgements)
    summary = {
        "table": str(table_out),
        "table_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "counts": table,
        "skipped_files_not_opened": skipped,
        "inputs": inputs,
        "weeks": [
            {
                "pair": j.pair,
                "friday": j.friday,
                "status": j.status,
                "mark": j.mark,
                "rule": j.rule,
                "offset": j.offset,
                "reason": j.reason,
                "detail": list(j.detail),
                "partner_assumed": j.partner_assumed,
            }
            for j in judgements
            if j.observation is not None
        ],
    }
    (work_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (work_dir / "counts.md").write_text(counts_markdown(table), encoding="utf-8")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    parser.add_argument("--csv-root", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--table-out", type=Path, required=True)
    args = parser.parse_args(argv)
    summary = run(
        args.csv_root,
        args.work_dir,
        args.table_out,
        lambda table: snapshot_reader(args.snapshots, table),
    )
    print(f"表の案: {summary['table']}（SHA-256 {summary['table_sha256']}）")
    print(counts_markdown(summary["counts"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
