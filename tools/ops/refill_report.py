"""補充の後の「残存欠落と実行可能な連続期間」の報告を作る（D03 §14.14 の段 10・11、§14.15）。

報告の保存先は ``docs/data/research_history_gaps.md``（RF-9 の決定。新しい snapshot の内容に
書き直し、旧 snapshot の数字は比較の表と旧 snapshot の CSV に残す）。本スクリプトは、その書き
直しの材料になる報告の本文（Markdown）と、残存欠落の区間ごとの CSV を作る。文書そのものは人が
書き直す（本スクリプトは文書を上書きしない）。

報告の規則は D03 v1.17 §14.15（2026-10-01 の人間の決定）:

- **入力の限定**: 正式な報告の入力は、分類と確定を済ませ承認された新 snapshot に限る。承認されて
  いない snapshot からの出力は、表題とファイル名に「下書き」と明示する。
- **残存欠落 1 件ごとに分けて示す**: (a) 現在の状態（理由の語彙）、(b) 取得・検証を試みた履歴
  （関係する計画と結果を全件。上書きしない）、(c) 休場の候補の印（理由とは別の列）、(d) 根拠と
  なる計画の識別子。
- **前後関係は参照関係で決める**: 記録 X が記録 Y より前とみなすのは、X の補充分が Y の入力
  snapshot に（重ねた補充を辿って）含まれるときだけ。補充分の数や識別子の並びで 1 つを選ばない。
  比較できない記録が残れば併記する。
- **自動収集**: 補充の保存先から、入力 snapshot を問わず計画と補充分をすべて集め、足ごとに
  突き合わせる（2026-10-01 の人間の決定「R4 は置き場の全計画」）。保存先の中に読めないものが
  あって網羅性を確かめられなければ、どの記録も無い足を「対象だが計画・試行されていない」と
  せず「理由未確定」とする。
- **件数の表示**: 理由ごとに件数の列を分け、複数の理由を含む区間を 1 つの理由として数えない。

v1.19 の追記（D03 §14.15。2026-10-05 の人間の決定）:

- **配信元の値の差**: 状態の語彙に「配信元の値の差」（`SOURCE_DIFFERENCE`）を足し、塊ごとに理由
  として不一致の足の数と差の最大（価格と pip）を示す。
- **補正の前の snapshot を入力にした計画**（人間の決定 DST-4）: 集めた記録のうち、入力 snapshot の
  時刻ラベルの補正規則が新 snapshot と違うもの（補正の前の snapshot を入力にした計画）は、対象の週の
  足の鍵の開始時刻を新 snapshot の補正規則のとおり +1 時間に読み替えてから突き合わせ、「補正の前の
  入力」の印を付ける。
- **読み替えで足の鍵が重なるとき**（D03 §14.15 の v1.20。2026-10-05 の決定 1、2026-10-06 の決定 B）:
  1 つの記録の中で、読み替えた足の鍵が読み替えない足の鍵と重なれば、重なった鍵と元の 2 つの鍵を
  「網羅性を確かめられない理由」に載せる。その記録での重なった足の結果は「理由未確定」1 つとし、
  元の 2 つの記録（元の鍵とそれぞれの結果）はどちらも履歴に残す（黙って片方を消さない）。
- **未照合の原因**（D03 §14.15 の v1.20）: 未照合の足の履歴に、塊の原因（照合できる足が無い／
  照合用の足を作れない。配信元の値の差の併記を含む。決定 A）を示す。
- **比べる旧 snapshot と休場の候補区間**（人間の決定 DST-5・DST-6）: 旧 snapshot と、休場の候補
  1・2・9 の候補区間を作る snapshot は、どちらも補正後の snapshot（新 snapshot と同じ補正規則の
  もの）に限る。補正の前の snapshot から作った候補区間は印に使わない（読み替えも当てない）。

v1.21 の追記（D03 §3.4.2・§14.15。2026-10-06・2026-10-07 の人間の決定）:

- **保留の休場の候補は 1・2・10**: 候補 9 は閉じた。候補 10（2021年クリスマスイブのUSDCHF欠落
  候補）の候補区間は USDCHF/15m/bid の 2021-12-24T21:00Z〜21:30Z の 1 区間の列挙で、印「10」は
  この区間と重なる残存欠落にだけ付ける（「金曜 NY 16 時台」のような規則で候補区間を作らない）。
- **未照合の塊は記録元ごとに分けて示す**: 補充分・不合格の計画ごとに数と一覧を出し、合計は
  「記録上の延べ N 塊」と明記する。補正の前の入力の計画の塊は、補正後の時刻へ読み替えた時刻と、
  元の時刻と「補正前の入力」の印を示す。

v1.22 の追記（D03 §14.7.1・§14.15 の書式の 2。2026-10-09 の人間の決定 R-1b、2026-10-13 の人間の
決定（PR #78 の仮置き 8））:

- **照合の方法ごとの塊の数と一覧**: 記録元（補充分・不合格の計画）ごとに、照合の方法（塊の時間
  ファイルの中／直前 24 時間以内／両側照合）別に、補充した塊と補充しなかった塊の数と一覧を示す。
  両側照合の塊は前側・後側それぞれの照合時刻・結果・欠落区間からの距離を一覧に含める。足の出所は
  ``dukascopy_refill`` のままで、方法は出所とは別に示す。
- **v1.22 より前の記録**（照合の方法の記録を持たない補充分・計画）の塊は、方法を推定せず「照合の
  方法の記録なし（v1.22 より前の記録）」の別の区分として示す（網羅性の判定には使わない）。

**入力の検算は本体の関数だけで行う**（2026-10-01 の人間の決定。報告の側で読み方を書き直さ
ない）: snapshot の manifest は ``snapshot_store(...).read_manifest``（内容から識別子を計算し
直す）、補充分・計画・取得記録は ``marketdata.application.refill_inventory``（書き出しと受入れが
使う ``verify_refill_directory``・``require_plan_matches``・``read_journal``・
``finalized_refills``・``derive_state`` を呼ぶ）。本スクリプトに残すのは、検算済みの型からの
集計と表示だけ。

読むもの（戦略の成績は読まない。D03 §14.2 の 7）: snapshot の ``manifest.json``、補充分の
``refill_manifest.json`` と ``validation.json``、作業ディレクトリの ``plan.json`` と
``journal.jsonl``。

出力（報告と CSV）は「存在すれば失敗」: 出力先にどちらかが既にあれば、どちらも書かずに止める。

実行はリポジトリのルートディレクトリで ``uv run python -m tools.ops.refill_report …``（``tools``
パッケージとして import するため、ファイルのパスを直接渡す形では動かない）。
"""

from __future__ import annotations

import argparse
import csv
import shlex
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from odyssey_fx.app.composition import refill_store, snapshot_manifest_payload, snapshot_store
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.application.ports import RefillStore
from odyssey_fx.marketdata.application.refill_fetch import PlanState
from odyssey_fx.marketdata.application.refill_finalize import refill_ids_in_sources
from odyssey_fx.marketdata.application.refill_inventory import (
    RefillInventory,
    Rejection,
    VerifiedRefill,
    load_verified_refill,
    survey_refill_store,
)
from odyssey_fx.marketdata.domain.errors import MarketDataError
from odyssey_fx.marketdata.domain.refill import (
    ChunkReconciliation,
    ReconciliationMethod,
    RefillPlan,
    SideRecord,
)
from odyssey_fx.marketdata.domain.refill_validation import (
    NotBuiltBar,
    NotBuiltReason,
    SourceDifferenceChunk,
    UnreconciledChunk,
)
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import SnapshotManifest
from odyssey_fx.marketdata.domain.time_label_correction import TimeLabelCorrectionRule
from tools.ops import research_history_gaps as rhg

# --- 語彙 ----------------------------------------------------------------------------

#: 残存欠落の足の「現在の状態」（D03 §14.15 の 3。CSV の値）。日本語の意味は ``STATE_LABELS``。
NOT_FETCHED = "NOT_FETCHED"
PROVIDER_NO_TICKS = "PROVIDER_NO_TICKS"
UNRECONCILED = "UNRECONCILED"
OUT_OF_SCOPE = "OUT_OF_SCOPE"
VALIDATION_REJECTED = "VALIDATION_REJECTED"
NOT_PLANNED = "NOT_PLANNED"
UNDETERMINED = "UNDETERMINED"
SOURCE_DIFFERENCE = "SOURCE_DIFFERENCE"

STATE_LABELS: dict[str, str] = {
    NOT_FETCHED: "取得できなかった（HTTP 404 を含む）",
    PROVIDER_NO_TICKS: "提供元にも tick が無い",
    UNRECONCILED: "未照合（判断待ち）",
    OUT_OF_SCOPE: "補充の対象外（研究履歴区分の外）",
    VALIDATION_REJECTED: "検証で不合格になり補充しなかった",
    SOURCE_DIFFERENCE: "配信元の値の差",
    NOT_PLANNED: "対象だが計画・試行されていない",
    UNDETERMINED: "理由未確定",
}
STATE_ORDER: tuple[str, ...] = tuple(STATE_LABELS)

#: 記録の結果のうち、状態の語彙に無いもの（履歴にだけ出る）。状態としては「理由未確定」。
BUILT = "BUILT"  # 補充分が足を作り、その補充分が新 snapshot に入っている（なお欠落なら食い違い）
BUILT_NOT_IN_SNAPSHOT = "BUILT_NOT_IN_SNAPSHOT"  # 足を作ったが、その補充分は新 snapshot に無い
IN_PROGRESS = "IN_PROGRESS"  # 計画はあるが、書き出しも不合格もまだ無い
#: 補正の前の入力の記録で、読み替えた足の鍵が読み替えない足の鍵と重なった（D03 §14.15 の v1.20、
#: 決定 B）。元の 2 つの記録は履歴に示す。
RELABEL_OVERLAP = "RELABEL_OVERLAP"

RESULT_LABELS: dict[str, str] = {
    **STATE_LABELS,
    BUILT: "補充した（新 snapshot に入っている）",
    BUILT_NOT_IN_SNAPSHOT: "補充した（その補充分は新 snapshot に無い）",
    IN_PROGRESS: "計画・取得の途中（書き出しも不合格もまだ無い）",
    RELABEL_OVERLAP: "読み替えで足の鍵が重なった（重なった 2 つの記録を履歴に示す）",
}
RESULT_TO_STATE: dict[str, str] = {
    NOT_FETCHED: NOT_FETCHED,
    PROVIDER_NO_TICKS: PROVIDER_NO_TICKS,
    UNRECONCILED: UNRECONCILED,
    VALIDATION_REJECTED: VALIDATION_REJECTED,
    SOURCE_DIFFERENCE: SOURCE_DIFFERENCE,
    BUILT: UNDETERMINED,
    BUILT_NOT_IN_SNAPSHOT: UNDETERMINED,
    IN_PROGRESS: UNDETERMINED,
    RELABEL_OVERLAP: UNDETERMINED,
}

#: 作らなかった理由（本体の語彙。D03 §14.8 の表）から結果への対応。
NOT_BUILT_TO_RESULT: dict[NotBuiltReason, str] = {
    NotBuiltReason.HOUR_NOT_FETCHED: NOT_FETCHED,
    NotBuiltReason.PROVIDER_EMPTY: PROVIDER_NO_TICKS,
    NotBuiltReason.NO_TICK_IN_BAR: PROVIDER_NO_TICKS,
    NotBuiltReason.UNRECONCILED: UNRECONCILED,
    NotBuiltReason.SOURCE_DIFFERENCE: SOURCE_DIFFERENCE,
}

#: 休場の候補（保留。D03 §3.4.2 の候補 1・2・10。RF-11・RF-12 と 2026-10-07 の人間の決定）。
#: 候補 9 は閉じた（2026-10-06 の人間の決定。D03 v1.21）。
HOLIDAY_CANDIDATES: tuple[str, ...] = ("1", "2", "10")

#: 列挙で定める候補区間（系列, 始端, 終端, 番号。UTC の半開区間）。候補 10 は「2021年クリスマス
#: イブのUSDCHF欠落候補」で、対象は USDCHF/15m/bid の 2021-12-24T21:00Z〜21:30Z に限る（D03 v1.21
#: §3.4.2。休場と認定した名前ではない。規則で区間を広げない）。
ENUMERATED_CANDIDATES: tuple[tuple[tuple[str, str], datetime, datetime, str], ...] = (
    (
        ("USDCHF", "15m@v1"),
        datetime(2021, 12, 24, 21, 0, tzinfo=UTC),
        datetime(2021, 12, 24, 21, 30, tzinfo=UTC),
        "10",
    ),
)

RESIDUAL_FIELDS: tuple[str, ...] = (
    "symbol",
    "timeframe",
    "start_utc",
    "end_utc",
    "duration_hours",
    "year_of_bar_end",
    "bar_count",
    "states",
    *(f"bars_{state}" for state in STATE_ORDER),
    "bars_with_unordered_records",
    "holiday_candidate_pending",
    "holiday_candidates",
    "basis_plan_ids",
    "history",
)

#: 時間足の足の長さ（残存欠落の区間を足 1 本ずつにほどくため）。
BAR_LENGTH: dict[str, timedelta] = {"15m@v1": timedelta(minutes=15), "1h@v1": timedelta(hours=1)}

BarKey = tuple[str, str, datetime]


class ReportInputError(RuntimeError):
    """報告の入力（snapshot・補充分）が読めない・食い違う。"""


# --- 読み込み（本体の検算を呼ぶだけ）----------------------------------------------------


@dataclass(frozen=True)
class Snapshot:
    """本体の読込で識別子を計算し直して確かめた snapshot の manifest と、その集計用の形。"""

    snapshot_id: str
    manifest: SnapshotManifest
    payload: dict[str, Any]

    @property
    def refill_ids(self) -> tuple[str, ...]:
        """``sources`` が指す補充分の識別子（本体の ``refill_ids_in_sources``）。"""
        return refill_ids_in_sources([source.path for source in self.manifest.sources])


def load_snapshot(snapshot_root: Path, snapshot_id: str) -> Snapshot:
    """確定済みの snapshot の manifest を本体の読込で読む（D03 §3.7.1、§14.15 の R1）。

    ``snapshot_store(...).read_manifest`` が形・承認の記録の構造を確かめ、内容から識別子を計算
    し直して記録と照らす。その識別子がディレクトリ名と一致することを確かめてから使う（改変
    された manifest から報告を作らない）。暫定 snapshot（``_pending/``）は入力にできない。
    """
    try:
        manifest = snapshot_store(snapshot_root).read_manifest(snapshot_id)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReportInputError(
            f"snapshot の manifest を確かめられない: {snapshot_root / snapshot_id} ({exc})"
        ) from exc
    if str(manifest.snapshot_id()) != snapshot_id:
        raise ReportInputError(
            f"snapshot_id がディレクトリ名と一致しない: {snapshot_root / snapshot_id}"
        )
    return Snapshot(snapshot_id, manifest, dict(snapshot_manifest_payload(manifest)))


def load_refill(store: RefillStore, refill_id: str) -> VerifiedRefill:
    """補充分を本体の W5 の検算（``load_verified_refill``）を済ませて読む。"""
    try:
        return load_verified_refill(store, refill_id)
    except MarketDataError as exc:
        raise ReportInputError(f"補充分の検算が合わない: {refill_id} ({exc})") from exc


def snapshot_chain(
    snapshot_root: Path, store: RefillStore, snapshot_id: str
) -> dict[str, frozenset[str]]:
    """対象 snapshot とその前の snapshot ごとに、含む補充分を重ねた補充まで辿った集合。

    snapshot S の集合は、S の ``sources`` が指す補充分と、その補充分の入力 snapshot の集合の
    和。前後関係（D03 §14.15 の R3）の判定に使う。読めない snapshot・補充分があれば止める
    （前後関係を確かめられないため）。
    """
    closures: dict[str, frozenset[str]] = {}
    _close(snapshot_root, store, snapshot_id, closures)
    return closures


def extend_chain(
    snapshot_root: Path,
    store: RefillStore,
    chain: dict[str, frozenset[str]],
    snapshot_ids: set[str],
) -> list[str]:
    """集めた記録の入力 snapshot についても、補充分の参照を辿った集合を ``chain`` に足す。

    R4 は保存先の全計画を集めるので、新 snapshot の祖先でない snapshot を入力にした記録も
    ある。その前後関係（R3）を確かめるために辿る。読めなければ止めずに、網羅性を確かめられ
    ない理由として返す（その記録の前後を確かめられないため）。
    """
    problems: list[str] = []
    for snapshot_id in sorted(snapshot_ids - set(chain)):
        try:
            _close(snapshot_root, store, snapshot_id, chain)
        except ReportInputError as exc:
            problems.append(f"記録の入力 snapshot の補充分の参照を辿れない: {snapshot_id}（{exc}）")
    return problems


def _close(
    snapshot_root: Path,
    store: RefillStore,
    snapshot_id: str,
    closures: dict[str, frozenset[str]],
) -> None:
    """``snapshot_id`` から補充分の参照を辿り、``closures`` に足す（読めなければ止める）。"""
    visiting: set[str] = set()
    found_here: dict[str, frozenset[str]] = {}

    def closure(current: str) -> frozenset[str]:
        if current in closures:
            return closures[current]
        if current in found_here:
            return found_here[current]
        if current in closures:
            return closures[current]
        if current in visiting:
            raise ReportInputError(f"snapshot と補充分の参照が循環している: {current}")
        visiting.add(current)
        found: set[str] = set()
        for refill_id in load_snapshot(snapshot_root, current).refill_ids:
            found.add(refill_id)
            found |= closure(load_refill(store, refill_id).manifest.snapshot_id)
        visiting.discard(current)
        found_here[current] = frozenset(found)
        return found_here[current]

    closure(snapshot_id)
    closures.update(found_here)


# --- 記録（検算済みの型から作る）--------------------------------------------------------


@dataclass(frozen=True)
class Record:
    """取得・検証を試みた記録 1 件（補充分 1 つ、取得記録の不合格の行 1 つ、または途中の計画）。

    ``is_state`` は、その計画の現在の状態を表す記録か（D03 §14.12: 補充分があれば補充分、
    無ければ最後の検証が不合格のままならその行、どちらでもなければ途中の計画）。状態を表さない
    記録（後で取り直した計画の古い不合格の行など）は履歴にだけ出る。
    """

    plan_id: str
    input_snapshot: str
    source: str
    refill_id: str | None
    recorded_at: str
    is_state: bool
    results: dict[BarKey, str]
    rejection: Rejection | None = None
    #: 入力 snapshot の補正規則が新 snapshot と違い、足の鍵を読み替えた記録（「補正の前の入力」。
    #: D03 §14.15 の v1.19、人間の決定 DST-4）。
    pre_correction: bool = False
    #: 読み替えに使った新 snapshot の補正規則（``pre_correction`` のときだけ。報告の第 2 節で塊の
    #: 時刻を補正後の時刻へ読み替えて示すため。D03 §14.15 の v1.21）。
    relabel: TimeLabelCorrectionRule | None = None
    #: 足ごとの結果の注記（未照合の原因。D03 §14.15 の v1.20）。履歴にだけ出る。
    notes: dict[BarKey, str] = field(default_factory=dict)
    #: 読み替えで鍵が重なった足ごとの元の記録 ``(元の開始時刻, 結果, 注記)``（決定 B）。
    #: その足の ``results`` は ``RELABEL_OVERLAP``（状態は「理由未確定」）。
    overlaps: dict[BarKey, tuple[tuple[datetime, str, str], ...]] = field(default_factory=dict)


@dataclass
class Collection:
    """補充の保存先から集めた記録と、網羅性を確かめられなかった理由。"""

    records: list[Record]
    problems: list[str]
    plan_count: int = 0
    refill_count: int = 0

    @property
    def complete(self) -> bool:
        return not self.problems


def _bar_key(series: SeriesId, start: UtcTime) -> BarKey:
    return str(series.symbol), str(series.timeframe), start.value


#: 記録の足の鍵の読み替え（補正の前の入力の記録だけ。D03 §14.15 の v1.19、人間の決定 DST-4）。
#: 新 snapshot の補正規則。`None` なら読み替えない。
Relabel = TimeLabelCorrectionRule | None


def _relabelled(series: SeriesId, start: UtcTime, relabel: Relabel) -> BarKey:
    """足の鍵。補正の前の入力の記録なら、新 snapshot の補正規則のとおり対象の週の足を読み替える。"""
    if relabel is not None and relabel.applies(series, start):
        return _bar_key(series, start + relabel.shift)
    return _bar_key(series, start)


Origin = tuple[SeriesId, UtcTime]
#: 足 1 本（元の鍵）の結果と注記。
Outcome = Callable[[Origin], tuple[str, str]]


def _not_built(items: tuple[NotBuiltBar, ...]) -> dict[Origin, str]:
    return {(item.series, item.start): NOT_BUILT_TO_RESULT[item.reason] for item in items}


def _unreconciled_notes(
    plan: RefillPlan,
    chunks: tuple[UnreconciledChunk, ...],
    differences: tuple[SourceDifferenceChunk, ...] = (),
    reconciliations: tuple[ChunkReconciliation, ...] | None = None,
    relabel: Relabel = None,
) -> dict[Origin, str]:
    """未照合の塊の対象足ごとの原因の注記（D03 §14.15 の v1.20。履歴に示す）。

    塊は系列ごとに、計画の対象足のうち塊の開始時刻から対象足の数だけ続く足（本体の塊の記録の
    作り方と同じ。計画の対象足は系列・時刻の順）。両側照合で補充しなかった塊（未照合・配信元の
    値の差）は、どちらの側が何だったか（照合時刻・結果・取得不能の原因）も添える（D03 §14.15 の
    R2 (a) と §14.7.1 の「報告」。v1.22）。
    """
    by_series: dict[SeriesId, list[UtcTime]] = defaultdict(list)
    for bar in plan.target_bars:
        by_series[bar.series].append(bar.start)
    bilateral = {
        (record.series, record.chunk_start): record
        for record in reconciliations or ()
        if record.method is ReconciliationMethod.BILATERAL
    }

    def sides_of(series: SeriesId, start: UtcTime) -> str:
        record = bilateral.get((series, start))
        if record is None:
            return ""
        return "。両側照合: " + "・".join(
            _side_text(side, series, relabel) for side in record.sides
        )

    notes: dict[Origin, str] = {}
    marked: list[tuple[SeriesId, UtcTime, int, str]] = [
        (
            chunk.series,
            chunk.chunk_start,
            chunk.target_count,
            "原因 "
            + "+".join(cause.value for cause in chunk.causes)
            + sides_of(chunk.series, chunk.chunk_start),
        )
        for chunk in chunks
    ]
    marked += [
        (
            item.series,
            item.chunk_start,
            item.target_count,
            sides_of(item.series, item.chunk_start)[1:],
        )
        for item in differences
        if (item.series, item.chunk_start) in bilateral
    ]
    for series, chunk_start, count, text in marked:
        starts = by_series.get(series, [])
        if chunk_start not in starts:
            continue
        index = starts.index(chunk_start)
        for start in starts[index : index + count]:
            notes[(series, start)] = text
    return notes


def _outcome(not_built: dict[Origin, str], notes: dict[Origin, str], default: str) -> Outcome:
    def outcome(origin: Origin) -> tuple[str, str]:
        return not_built.get(origin, default), notes.get(origin, "")

    return outcome


@dataclass(frozen=True)
class _Keyed:
    results: dict[BarKey, str]
    notes: dict[BarKey, str]
    overlaps: dict[BarKey, tuple[tuple[datetime, str, str], ...]]


def _keyed(plan: RefillPlan, outcome: Outcome, relabel: Relabel) -> _Keyed:
    """記録の足ごとの結果を、読み替えた後の鍵で引けるようにする（D03 §14.15 の v1.19・v1.20）。

    読み替えた鍵が同じ記録の別の足の鍵と重なれば、どちらの結果も選ばずに ``RELABEL_OVERLAP``
    とし、元の記録をすべて ``overlaps`` に残す（決定 1・B。黙って片方を消さない）。
    """
    grouped: dict[BarKey, list[tuple[datetime, str, str]]] = defaultdict(list)
    for bar in plan.target_bars:
        result, note = outcome((bar.series, bar.start))
        grouped[_relabelled(bar.series, bar.start, relabel)].append((bar.start.value, result, note))
    keyed = _Keyed({}, {}, {})
    for key, items in grouped.items():
        if len(items) == 1:
            (_, result, note) = items[0]
            keyed.results[key] = result
            if note:
                keyed.notes[key] = note
        else:
            keyed.results[key] = RELABEL_OVERLAP
            keyed.overlaps[key] = tuple(sorted(items))
    return keyed


def _overlap_problems(record: Record) -> list[str]:
    """読み替えで鍵が重なった足を「網羅性を確かめられない理由」に載せる文（決定 1）。"""
    return [
        f"補正の前の入力の記録の読み替えで足の鍵が重なった（計画 {record.plan_id} の"
        f" {record.source}）: {symbol} {timeframe} {rhg.fmt_utc(start)} ← 元の鍵 "
        + "・".join(rhg.fmt_utc(origin) for origin, _, _ in items)
        for (symbol, timeframe, start), items in sorted(record.overlaps.items())
    ]


def records_from(
    inventory: RefillInventory,
    in_snapshot: frozenset[str],
    relabels: dict[str, Relabel] | None = None,
) -> Collection:
    """本体が集めて検算した補充分と計画（``survey_refill_store``）から記録を作る。

    ``relabels`` は入力 snapshot の識別子から、その記録の足の鍵を読み替える補正規則（補正の前の
    入力の記録だけが持つ。``input_relabels``）。載っていない入力は読み替えない。
    """
    table = relabels or {}
    records: list[Record] = []
    plans_with_refill: set[str] = set()

    def add(
        plan: RefillPlan,
        outcome: Outcome,
        relabel: Relabel,
        **fields: Any,
    ) -> None:
        keyed = _keyed(plan, outcome, relabel)
        records.append(
            Record(
                **fields,
                results=keyed.results,
                pre_correction=relabel is not None,
                relabel=relabel,
                notes=keyed.notes,
                overlaps=keyed.overlaps,
            )
        )

    for refill in inventory.refills:
        manifest = refill.manifest
        built = BUILT if manifest.refill_id in in_snapshot else BUILT_NOT_IN_SNAPSHOT
        add(
            manifest.plan,
            _outcome(
                _not_built(manifest.not_built),
                _unreconciled_notes(
                    manifest.plan,
                    manifest.unreconciled,
                    manifest.source_differences,
                    manifest.reconciliations,
                    table.get(manifest.snapshot_id),
                ),
                built,
            ),
            table.get(manifest.snapshot_id),
            plan_id=manifest.plan_id,
            input_snapshot=manifest.snapshot_id,
            source=f"refill:{manifest.refill_id}",
            refill_id=manifest.refill_id,
            recorded_at=str(manifest.created_at),
            is_state=True,
        )
        plans_with_refill.add(manifest.plan_id)
    for plan in inventory.plans:
        relabel = table.get(plan.plan.snapshot_id)
        rejected_now = plan.state is PlanState.REJECTED and plan.plan_id not in plans_with_refill
        for rejection in plan.rejections:
            add(
                plan.plan,
                _outcome(
                    _not_built(rejection.not_built),
                    _unreconciled_notes(
                        plan.plan,
                        rejection.unreconciled,
                        tuple(item.chunk for item in rejection.source_differences),
                        rejection.reconciliations,
                        relabel,
                    ),
                    VALIDATION_REJECTED,
                ),
                relabel,
                plan_id=plan.plan_id,
                input_snapshot=plan.plan.snapshot_id,
                source=f"journal:{rejection.line}",
                refill_id=None,
                recorded_at=str(rejection.record.at),
                is_state=rejected_now and rejection is plan.rejections[-1],
                rejection=rejection,
            )
        if plan.plan_id not in plans_with_refill and not rejected_now:
            add(
                plan.plan,
                _outcome({}, {}, IN_PROGRESS),
                relabel,
                plan_id=plan.plan_id,
                input_snapshot=plan.plan.snapshot_id,
                source="plan",
                refill_id=None,
                recorded_at="" if plan.last_at is None else str(plan.last_at),
                is_state=True,
            )
    problems = list(inventory.problems)
    for record in records:
        problems.extend(_overlap_problems(record))
    return Collection(
        records,
        problems,
        plan_count=len(inventory.plans),
        refill_count=len(inventory.refills),
    )


def correction_of(snapshot: Snapshot) -> TimeLabelCorrectionRule | None:
    """snapshot の manifest に記録された時刻ラベルの補正規則（無ければ「補正なし」の ``None``）。"""
    record = snapshot.manifest.conversion.time_label_correction
    return None if record is None else record.rule


def input_relabels(
    snapshot_root: Path, input_ids: set[str], new_rule: TimeLabelCorrectionRule | None
) -> tuple[dict[str, Relabel], list[str]]:
    """記録の入力 snapshot ごとに、足の鍵の読み替えを決める（D03 §14.15 の v1.19、DST-4）。

    入力 snapshot の補正規則が新 snapshot と同じなら読み替えない。入力が補正なしで新 snapshot に
    補正規則があれば、新 snapshot の規則のとおり対象の週の足を +1 時間に読み替える。入力の manifest
    が読めないとき、または入力にも別の補正規則があるとき（設計が読み替えを定めていない組み合わせ）は
    読み替えを決められないので、網羅性を確かめられない理由として返す（その記録は読み替えない）。
    """
    relabels: dict[str, Relabel] = {}
    problems: list[str] = []
    for snapshot_id in sorted(input_ids):
        try:
            rule = correction_of(load_snapshot(snapshot_root, snapshot_id))
        except ReportInputError as exc:
            problems.append(
                f"記録の入力 snapshot の補正規則を確かめられない: {snapshot_id}（{exc}）"
            )
            continue
        if rule == new_rule:
            continue
        if rule is None and new_rule is not None:
            relabels[snapshot_id] = new_rule
            continue
        problems.append(
            f"記録の入力 snapshot {snapshot_id} の補正規則が新 snapshot と違い、読み替えを決め"
            "られない"
            "（設計は補正なしの入力から補正規則のある新 snapshot への読み替えだけを定める）"
        )
    return relabels, problems


def collect_records(
    snapshot_root: Path,
    store: RefillStore,
    chain: dict[str, frozenset[str]],
    in_snapshot: frozenset[str],
    new_rule: TimeLabelCorrectionRule | None = None,
) -> Collection:
    """保存先にある計画・補充分の記録を、入力 snapshot を問わずすべて集める（R4）。

    集めて検算するのは本体（``survey_refill_store``）。記録の入力 snapshot の参照も辿って
    ``chain`` に足す（R3 の前後関係のため。足ごとの突き合わせは ``bar_states``）。保存先その
    ものや記録の入力 snapshot が読めなければ、網羅性を確かめられないとする。
    """
    try:
        inventory = survey_refill_store(store)
    except (MarketDataError, OSError) as exc:
        return Collection([], [f"補充の保存先が読めない: {exc}"])
    inputs = {item.manifest.snapshot_id for item in inventory.refills} | {
        item.plan.snapshot_id for item in inventory.plans
    }
    problems = extend_chain(snapshot_root, store, chain, inputs)
    relabels, relabel_problems = input_relabels(snapshot_root, inputs, new_rule)
    collection = records_from(inventory, in_snapshot, relabels)
    collection.problems.extend(problems)
    collection.problems.extend(relabel_problems)
    return collection


# --- 足ごとの状態 ----------------------------------------------------------------------


@dataclass(frozen=True)
class BarState:
    """残存欠落の足 1 本の現在の状態（D03 §14.15 の (a)・(d)）。"""

    states: tuple[str, ...]
    basis: tuple[str, ...]
    unordered: bool


def precedes(earlier: Record, later: Record, chain: dict[str, frozenset[str]]) -> bool:
    """``earlier`` が ``later`` より前と確かめられるか（参照関係だけで決める）。

    ``earlier`` の補充分が ``later`` の入力 snapshot に（重ねた補充を辿って）含まれるときだけ
    前とする。補充分の無い記録（不合格・途中）は、どの記録の入力にも入らないので前と言えない。
    """
    if earlier.refill_id is None:
        return False
    return earlier.refill_id in chain.get(later.input_snapshot, frozenset())


def bar_states(
    bars: list[BarKey],
    collection: Collection,
    chain: dict[str, frozenset[str]],
) -> dict[BarKey, BarState]:
    """残存欠落の足ごとの現在の状態。

    その足を対象にした「状態を表す記録」のうち、参照関係で後の記録が無いもの（最も後の記録）の
    結果を状態にする。最も後の記録が 2 つ以上あれば併記する（1 つを選ばない）。どの記録も無い足
    は、網羅性を確かめられたときだけ「対象だが計画・試行されていない」、確かめられなければ
    「理由未確定」。
    """
    covering: dict[BarKey, list[Record]] = defaultdict(list)
    wanted = set(bars)
    for record in collection.records:
        if not record.is_state:
            continue
        for bar in record.results:
            if bar in wanted:
                covering[bar].append(record)
    result: dict[BarKey, BarState] = {}
    for bar in bars:
        found = covering.get(bar, [])
        if not found:
            state = NOT_PLANNED if collection.complete else UNDETERMINED
            result[bar] = BarState((state,), (), False)
            continue
        latest = [
            record
            for record in found
            if not any(precedes(record, other, chain) for other in found if other is not record)
        ]
        states = {RESULT_TO_STATE[record.results[bar]] for record in latest}
        result[bar] = BarState(
            states=tuple(state for state in STATE_ORDER if state in states),
            basis=tuple(sorted({record.plan_id for record in latest})),
            unordered=len(latest) > 1,
        )
    return result


def _bars_of(gap: rhg.GapInterval) -> list[BarKey]:
    step = BAR_LENGTH[gap.timeframe]
    bars: list[BarKey] = []
    moment = gap.start
    while moment < gap.end:
        bars.append((gap.symbol, gap.timeframe, moment))
        moment += step
    return bars


# --- 休場の候補の印 --------------------------------------------------------------------


def candidate_number(gap: rhg.GapInterval) -> str | None:
    """PR #55 の帰属の規則で、欠落区間が保留の休場の候補 1・2（D03 §3.4.2）のどちらに当たるか。

    候補 9（金曜 NY 16 時台の欠落の規則）は閉じた（D03 v1.21）。候補 10 は規則でなく列挙
    （``ENUMERATED_CANDIDATES``）で定める。
    """
    attribution, _, _ = rhg.classify(gap)
    if attribution == rhg.CALENDAR_UNDECLARED_OR_PARTLY_SOURCE:
        return "1"
    if attribution == rhg.CALENDAR:
        return "2"
    return None


def candidate_intervals(
    merged: dict[tuple[str, str], list[rhg.Interval]],
) -> dict[tuple[str, str], list[tuple[datetime, datetime, str]]]:
    """候補区間（系列ごと）: 候補を定めた snapshot の欠落区間のうち候補 1・2 に当たるものと、
    列挙で定めた候補区間（候補 10。D03 v1.21 §3.4.2）。"""
    found: dict[tuple[str, str], list[tuple[datetime, datetime, str]]] = defaultdict(list)
    for (symbol, tf), gaps in merged.items():
        for start, end in gaps:
            number = candidate_number(rhg.GapInterval(symbol, tf, start, end))
            if number is not None:
                found[(symbol, tf)].append((start, end, number))
    for key, start, end, number in ENUMERATED_CANDIDATES:
        found[key].append((start, end, number))
    return found


def overlapping_candidates(
    gap: rhg.GapInterval,
    candidates: dict[tuple[str, str], list[tuple[datetime, datetime, str]]],
) -> list[str]:
    """残存欠落と重なる候補区間の番号（同じ系列。部分補充で欠落が短くなっても重なれば付く）。"""
    numbers = {
        number
        for start, end, number in candidates.get((gap.symbol, gap.timeframe), [])
        if gap.start < end and start < gap.end
    }
    return [number for number in HOLIDAY_CANDIDATES if number in numbers]


# --- 残存欠落の行 ----------------------------------------------------------------------


def _history(bars: list[BarKey], collection: Collection) -> list[tuple[str, str, str, str, int]]:
    """区間の足を対象にした記録をすべて（状態を表さない記録も）。記録した時刻の順。

    読み替えで鍵が重なった足は、重なった元の記録をどちらも示す（D03 §14.15 の v1.20、決定 B）。
    未照合の足は塊の原因を結果に添える（v1.20）。
    """
    counts: Counter[tuple[str, str, str, str]] = Counter()
    wanted = set(bars)

    def shown(result: str, note: str) -> str:
        return f"{result}（{note}）" if note else result

    for record in collection.records:
        source = f"{record.source}（補正の前の入力）" if record.pre_correction else record.source
        for bar, result in record.results.items():
            if bar not in wanted:
                continue
            if bar in record.overlaps:
                for origin, original, note in record.overlaps[bar]:
                    counts[
                        (
                            record.recorded_at,
                            record.plan_id,
                            f"{source}（読み替えで鍵が重なった。元の鍵 {rhg.fmt_utc(origin)}）",
                            shown(original, note),
                        )
                    ] += 1
                continue
            counts[
                (
                    record.recorded_at,
                    record.plan_id,
                    source,
                    shown(result, record.notes.get(bar, "")),
                )
            ] += 1
    return [(*key, count) for key, count in sorted(counts.items())]


def residual_rows(
    merged: dict[tuple[str, str], list[rhg.Interval]],
    collection: Collection,
    chain: dict[str, frozenset[str]],
    candidates: dict[tuple[str, str], list[tuple[datetime, datetime, str]]],
) -> list[dict[str, Any]]:
    """新しい snapshot の残存欠落の区間ごとの行（CSV）。"""
    gaps = [
        rhg.GapInterval(symbol, tf, start, end)
        for symbol in rhg.SYMBOLS
        for tf in rhg.TIMEFRAMES
        for start, end in merged[(symbol, tf)]
    ]
    states = bar_states([bar for gap in gaps for bar in _bars_of(gap)], collection, chain)
    rows: list[dict[str, Any]] = []
    for gap in gaps:
        bars = _bars_of(gap)
        per_state: Counter[str] = Counter()
        basis: set[str] = set()
        unordered = 0
        for bar in bars:
            state = states[bar]
            per_state.update(state.states)
            basis.update(state.basis)
            unordered += state.unordered
        numbers = overlapping_candidates(gap, candidates)
        rows.append(
            {
                "symbol": gap.symbol,
                "timeframe": gap.timeframe,
                "start_utc": rhg.fmt_utc(gap.start),
                "end_utc": rhg.fmt_utc(gap.end),
                "duration_hours": round(gap.hours, 2),
                "year_of_bar_end": gap.end.year,
                "bar_count": len(bars),
                "states": "|".join(state for state in STATE_ORDER if per_state[state]),
                **{f"bars_{state}": per_state[state] for state in STATE_ORDER},
                "bars_with_unordered_records": unordered,
                "holiday_candidate_pending": bool(numbers),
                "holiday_candidates": "|".join(numbers),
                "basis_plan_ids": "|".join(sorted(basis)),
                "history": " ; ".join(
                    f"{at or '時刻なし'} plan={plan} {source} {result}×{count}"
                    for at, plan, source, result, count in _history(bars, collection)
                ),
            }
        )
    return rows


# --- 報告の本文 ------------------------------------------------------------------------


def _windows(
    merged: dict[tuple[str, str], list[rhg.Interval]],
    bounds: dict[tuple[str, str], rhg.Interval],
) -> tuple[list[rhg.Interval], list[rhg.Interval]]:
    """20 系列すべてと USDJPY 15 分足の、欠落の無い連続区間（長い順）。"""
    if not bounds:
        return [], []
    lo_all = max(lo for lo, _ in bounds.values())
    hi_all = min(hi for _, hi in bounds.values())
    union = rhg.merge_adjacent([g for gaps in merged.values() for g in gaps])
    all_series = sorted(
        rhg.contiguous_windows(union, lo_all, hi_all), key=lambda w: w[1] - w[0], reverse=True
    )
    key = ("USDJPY", "15m@v1")
    usdjpy: list[rhg.Interval] = []
    if key in bounds:
        lo, hi = bounds[key]
        usdjpy = sorted(
            rhg.contiguous_windows(merged[key], lo, hi), key=lambda w: w[1] - w[0], reverse=True
        )
    return all_series, usdjpy


def _days(window: rhg.Interval) -> str:
    return f"{(window[1] - window[0]).total_seconds() / 86400:.2f}"


def _hours(gaps: list[rhg.Interval]) -> float:
    return sum((e - s).total_seconds() / 3600 for s, e in gaps)


def _shown_time(series: SeriesId, start: UtcTime, relabel: Relabel) -> str:
    """塊の時刻の表示。補正の前の入力の記録は補正後の時刻へ読み替え、元の時刻と印も示す
    （D03 §14.15 の v1.21。照合も読み替えた時刻で行う。決定 DST-4）。"""
    if relabel is None:
        return str(start)
    shown = start + relabel.shift if relabel.applies(series, start) else start
    return f"{shown}（元の時刻 {start}・補正前の入力）"


def _unreconciled_lines(
    refills: list[VerifiedRefill],
    rejected: list[Record],
    relabel_of: dict[str, Relabel],
) -> list[str]:
    """未照合の塊を記録元（補充分・不合格の計画）ごとに分けて示す（D03 §14.15 の v1.21）。

    合計は「記録上の延べ N 塊」と明記する（現在の補充の結果と過去の試行を 1 つの数で混同させない）。
    """
    groups: list[tuple[str, tuple[UnreconciledChunk, ...], Relabel]] = []
    for refill in refills:
        relabel = relabel_of.get(refill.manifest.plan_id)
        marked = "。補正前の入力" if relabel is not None else ""
        groups.append(
            (
                f"補充分 `{refill.manifest.refill_id[:12]}…`（新 snapshot に入っている。計画"
                f" `{refill.manifest.plan_id[:12]}…`{marked}）",
                refill.manifest.unreconciled,
                relabel,
            )
        )
    for rej in rejected:
        assert rej.rejection is not None
        marked = "。補正前の入力" if rej.pre_correction else ""
        groups.append(
            (
                f"不合格のままの計画 `{rej.plan_id[:12]}…`（{rej.source}{marked}）",
                rej.rejection.unreconciled,
                rej.relabel,
            )
        )
    total = sum(len(chunks) for _, chunks, _ in groups)
    lines = [
        "未照合の塊（補充分に書かず、人間の判断を待つ）は、記録元（補充分・不合格の計画）ごとに"
        "分けて示す（D03 §14.15 の v1.21）。補正前の入力の計画の塊の時刻は補正後の時刻へ読み替えて"
        "示し、括弧に元の時刻と「補正前の入力」の印を示す。",
        "",
        "| 記録元 | 未照合の塊 |",
        "|---|---|",
        *(f"| {label} | {len(chunks)} |" for label, chunks, _ in groups),
        "",
        f"記録上の延べ {total} 塊（上の記録元ごとの数の合計。同じ欠落を別の記録が重ねて数えうる"
        "ので、いま未照合の塊の数ではない）。",
        "",
    ]
    for label, chunks, relabel in groups:
        if not chunks:
            continue
        lines.append(f"{label}: {len(chunks)} 塊")
        lines += [
            f"- {item.series} {_shown_time(item.series, item.chunk_start, relabel)}"
            f"（対象足 {item.target_count} 本。原因 "
            + "+".join(cause.value for cause in item.causes)
            + (
                "。作れなかった照合用の足 "
                + ", ".join(
                    f"{series} {_shown_time(series, start, relabel)}"
                    for series, start in item.unbuilt_reconciliation_bars
                )
                if item.unbuilt_reconciliation_bars
                else ""
            )
            + "）"
            for item in chunks
        ]
        lines.append("")
    return lines


#: 照合の方法の表示名（D03 §14.7.1 の語彙）。
METHOD_LABELS: dict[ReconciliationMethod, str] = {
    ReconciliationMethod.IN_CHUNK: "塊の時間ファイルの中",
    ReconciliationMethod.PRECEDING_24H: "直前 24 時間以内",
    ReconciliationMethod.BILATERAL: "両側照合",
}
#: v1.22 より前の記録の区分（方法を推定しない。2026-10-13 の人間の決定。PR #78 の仮置き 8）。
NO_METHOD_LABEL = "照合の方法の記録なし（v1.22 より前の記録）"
SIDE_LABELS: dict[str, str] = {"BEFORE": "前側", "AFTER": "後側"}


def _side_text(side: SideRecord, series: SeriesId, relabel: Relabel) -> str:
    """両側照合の片側の表示（照合時刻・結果・欠落区間からの距離。取得不能は原因）。"""
    label = SIDE_LABELS[side.side.value]
    result = "（結果なし）" if side.result is None else side.result.value
    cause = "" if side.unavailable is None else f"（{side.unavailable.value}）"
    if side.reference_start is None:
        return f"{label} 照合用の時間なし 結果 {result}{cause}"
    assert side.distance_minutes is not None  # SideRecord の不変条件
    hours = side.distance_minutes / 60
    return (
        f"{label} {_shown_time(series, side.reference_start, relabel)}"
        f" 結果 {result}{cause} 距離 {hours:g} 時間"
    )


def _unbuilt_chunks(
    plan: RefillPlan,
    records: tuple[ChunkReconciliation, ...] | None,
    not_built: tuple[NotBuiltBar, ...],
) -> dict[tuple[str, str], str]:
    """足を 1 本も作らなかった塊の状態（作らなかった理由から。報告の方法別の表で使う）。

    塊の足は、その系列の対象足のうち塊の開始時刻から、同じ系列の次の塊の開始時刻の前まで。
    未照合・配信元の値の差でない塊でも、時間ファイルを取得できなかった・提供元に tick が無い
    などで足を 1 本も作らなかった塊は「補充した塊」に数えない（D03 §14.15 の書式の 2）。
    """
    if records is None:
        return {}
    reasons = {(item.series, item.start): item.reason for item in not_built}
    starts: dict[SeriesId, list[UtcTime]] = defaultdict(list)
    for record in records:
        starts[record.series].append(record.chunk_start)
    result: dict[tuple[str, str], str] = {}
    for record in records:
        later = [start for start in starts[record.series] if start > record.chunk_start]
        end = min(later, key=lambda start: start.value) if later else None
        bars = [
            bar
            for bar in plan.target_bars
            if bar.series == record.series
            and bar.start >= record.chunk_start
            and (end is None or bar.start < end)
        ]
        found = [reasons.get((bar.series, bar.start)) for bar in bars]
        if bars and all(reason is not None for reason in found):
            # 理由が混在すれば全部を示す（1 つの理由に潰さない。D03 §14.15 の R5 の趣旨）。
            states = [NOT_BUILT_TO_RESULT[reason] for reason in found if reason is not None]
            result[(str(record.series), str(record.chunk_start))] = "+".join(
                state for state in STATE_ORDER if state in states
            )
    return result


def _method_lines(
    refills: list[VerifiedRefill],
    rejected: list[Record],
    relabel_of: dict[str, Relabel],
) -> list[str]:
    """照合の方法ごとの塊の数と一覧を記録元ごとに示す（D03 §14.15 の書式の 2。v1.22）。"""
    groups: list[
        tuple[str, tuple[ChunkReconciliation, ...] | None, dict[tuple[str, str], str], Relabel]
    ] = []
    for refill in refills:
        manifest = refill.manifest
        outcome = {
            **_unbuilt_chunks(manifest.plan, manifest.reconciliations, manifest.not_built),
            **{
                (str(i.series), str(i.chunk_start)): SOURCE_DIFFERENCE
                for i in manifest.source_differences
            },
            # 未照合を最後に置き、配信元の値の差より優先する（R-1e）。
            **{(str(i.series), str(i.chunk_start)): UNRECONCILED for i in manifest.unreconciled},
        }
        groups.append(
            (
                f"補充分 `{manifest.refill_id[:12]}…`",
                manifest.reconciliations,
                outcome,
                relabel_of.get(manifest.plan_id),
            )
        )
    for rej in rejected:
        assert rej.rejection is not None
        outcome = {
            **{
                (str(i.series), str(i.chunk_start)): UNRECONCILED
                for i in rej.rejection.unreconciled
            },
            **{
                (str(i.chunk.series), str(i.chunk.chunk_start)): SOURCE_DIFFERENCE
                for i in rej.rejection.source_differences
            },
        }
        groups.append(
            (
                f"不合格のままの計画 `{rej.plan_id[:12]}…`",
                rej.rejection.reconciliations,
                outcome,
                rej.relabel,
            )
        )
    lines = [
        "照合の方法（塊の時間ファイルの中／直前 24 時間以内／両側照合）ごとの塊の数と一覧"
        "（D03 §14.15 の書式の 2・§14.7.1）。足の出所は `dukascopy_refill` のままで、方法は出所とは"
        "別の属性である。不合格のままの計画の塊は、どれも補充分に書かれていない。",
        "",
        "| 記録元 | 照合の方法 | 補充した塊 | 補充しなかった塊 |",
        "|---|---|---|---|",
    ]
    details: list[str] = []
    for label, records, outcome, relabel in groups:
        written = label.startswith("補充分")
        if records is None:
            lines.append(
                f"| {label} | {NO_METHOD_LABEL} | — | 未照合と配信元の値の差の塊は上の一覧 |"
            )
            continue
        for method in ReconciliationMethod:
            chosen = [record for record in records if record.method is method]
            if not chosen:
                continue
            kept = [
                record
                for record in chosen
                if not written or (str(record.series), str(record.chunk_start)) in outcome
            ]
            refilled = len(chosen) - len(kept)
            lines.append(f"| {label} | {METHOD_LABELS[method]} | {refilled} | {len(kept)} |")
            details.append(f"{label}・{METHOD_LABELS[method]}: {len(chosen)} 塊")
            for record in chosen:
                key = (str(record.series), str(record.chunk_start))
                state = outcome.get(key)
                shown = (
                    "・".join(STATE_LABELS[part] for part in state.split("+"))
                    if state is not None
                    else ("補充した" if written else "不合格の計画（書き出していない）")
                )
                sides = "。".join(_side_text(side, record.series, relabel) for side in record.sides)
                details.append(
                    f"- {record.series} {_shown_time(record.series, record.chunk_start, relabel)}"
                    f"（{shown}{'。' + sides if sides else ''}）"
                )
            details.append("")
    lines.append("")
    return lines + details


def render_report(
    *,
    old_id: str,
    new: Snapshot,
    candidates_id: str,
    old_merged: dict[tuple[str, str], list[rhg.Interval]],
    old_bounds: dict[tuple[str, str], rhg.Interval],
    new_merged: dict[tuple[str, str], list[rhg.Interval]],
    new_bounds: dict[tuple[str, str], rhg.Interval],
    refills: list[VerifiedRefill],
    collection: Collection,
    rows: list[dict[str, Any]],
    command: str,
) -> str:
    """報告の本文（Markdown。D03 §14.15 の 1〜5）。価格は書かない（前後の差は pip だけ）。"""
    manifest = new.manifest
    approval = manifest.approval
    refill_ids = ", ".join(f"`{item.manifest.refill_id}`" for item in refills) or "なし"
    rejected = [r for r in collection.records if r.is_state and r.rejection is not None]
    rejected_ids = ", ".join(f"`{r.plan_id}`" for r in rejected) or "なし"
    title = "# 補充の後の残存欠落と実行可能な連続期間（報告の材料）"
    lines: list[str] = [f"# 【下書き】{title[2:]}" if approval is None else title, ""]
    if approval is None:
        lines += [
            "**下書き**: 新 snapshot は承認されていない。正式な残存欠落の報告の入力は、分類と確定を"
            "済ませ承認された新 snapshot に限る（D03 §14.15）。承認の後に作り直すこと。",
            "",
        ]
    lines += ["## 1. 入力と出力の識別", ""]
    lines += [
        "| 項目 | 値 |",
        "|---|---|",
        f"| 旧 snapshot | `{old_id}` |",
        f"| 新 snapshot | `{new.snapshot_id}` |",
        "| 新 snapshot の承認 | "
        + (
            f"承認済み（{approval.approved_by}、{approval.approved_at}）"
            if approval is not None
            else "未承認（この出力は下書き）"
        )
        + " |",
        f"| カレンダー | `{manifest.conversion.calendar_id}` 版"
        f" {manifest.conversion.calendar_version} |",
        f"| 補充の識別子（新 snapshot に入っているもの） | {refill_ids} |",
        f"| 不合格のままの計画（自動収集） | {rejected_ids} |",
        f"| 休場の候補区間を定めた snapshot | `{candidates_id}` |",
        "",
    ]
    lines.append(
        f"補充の保存先の自動収集: 計画 {collection.plan_count} 件・補充分"
        f" {collection.refill_count} 件（入力 snapshot を問わず保存先のすべて）。"
        + (
            "保存先の中はすべて読めた（網羅性を確かめた）。"
            if collection.complete
            else "保存先に読めないものがあり網羅性を確かめられないので、どの記録も無い足は"
            "「理由未確定」とした:"
        )
    )
    lines += [f"- {problem}" for problem in collection.problems]
    lines += [
        "",
        "人間が消した作業ディレクトリ（`_work/<plan_id>/`）の計画は保存先から分からないので、"
        "この収集に入らない。",
        "",
    ]

    lines += ["## 2. 補充の結果", ""]
    lines += [
        "補充した足の出来高は 0 で、「出来高不明」を意味する"
        "（実際の出来高として使わない。D03 §14.6）。",
        "",
        "補充分ごとの行（補充を重ねたとき、前の補充分の「作らなかった」には後の補充分が"
        "補充した足も含まれる。行を足し合わせない）。",
        "",
        "| 補充分 | 系列 | 対象足 | 補充した | 作らなかった | 理由別（作らなかった足） |",
        "|---|---|---|---|---|---|",
    ]
    for refill in refills:
        by_reason: dict[SeriesId, Counter[str]] = defaultdict(Counter)
        for item in refill.manifest.not_built:
            by_reason[item.series][item.reason.value] += 1
        for count in refill.manifest.series_counts:
            detail = ", ".join(
                f"{reason} {number}" for reason, number in sorted(by_reason[count.series].items())
            )
            lines.append(
                f"| `{refill.manifest.refill_id[:12]}…` | {count.series} | {count.targets} |"
                f" {count.built} |"
                f" {count.not_built} | {detail or '—'} |"
            )
    lines.append("")
    relabel_of = {record.plan_id: record.relabel for record in collection.records}
    lines += _unreconciled_lines(refills, rejected, relabel_of)
    differences = [
        (item, relabel_of.get(refill.manifest.plan_id))
        for refill in refills
        for item in refill.validation.source_differences
    ] + [
        (item, rej.relabel)
        for rej in rejected
        if rej.rejection is not None
        for item in rej.rejection.source_differences
    ]
    lines.append(
        "配信元の値の差の塊（照合用の足が原データ histdata と一致せず、時刻ズレでも表現誤差でも"
        f"ない。補充分に書かない。D03 §14.7）: {len(differences)}"
    )
    lines += [
        f"- {item.chunk.series} {_shown_time(item.chunk.series, item.chunk.chunk_start, relabel)}"
        f"（対象足 {item.chunk.target_count} 本。"
        f"理由: 不一致の足 {item.mismatch_count} 本、差の最大 {item.max_difference}"
        f"（{item.max_difference_pips} pip））"
        for item, relabel in differences
    ]
    lines.append("")
    lines += _method_lines(refills, rejected, relabel_of)
    for refill in refills:
        validation = refill.validation
        review = [item for item in validation.neighbors if item.needs_review]
        short = refill.manifest.refill_id[:12]
        rounded = (
            "記録なし（v1.19 より前の形式）"
            if validation.rounding_matched_count is None
            else f"{validation.rounding_matched_count} 本"
        )
        lines.append(
            f"検証（`{short}…`）: 照合 {validation.reconciled_count} 本・"
            f"一致 {validation.matched_count} 本（うち価格の桁で丸めて初めて一致 {rounded}）、"
            f"範囲外の tick {validation.out_of_range_tick_count} 件、"
            f"bid が ask より大きい tick {validation.bid_above_ask_tick_count} 件"
            f"（合否に使わない）、「要確認」の印 {len(review)} 件"
        )
        lines += [
            f"- 要確認: {item.series} {item.chunk.start} {item.side.value}"
            f" 差 {item.difference_pips} pip"
            for item in review
        ]
    for rej in rejected:
        assert rej.rejection is not None
        marked = "（補正前の入力。理由の文の時刻は元の時刻）" if rej.pre_correction else ""
        lines.append(
            f"不合格の計画 `{rej.plan_id[:12]}…`{marked}: "
            + "; ".join(rej.rejection.record.reasons)
        )
    lines.append("")

    lines += ["## 3. 残存欠落", ""]
    lines += [
        "区間ごとの (a) 現在の状態・(b) 試行の履歴・(c) 休場の候補の印・(d) 根拠の計画は"
        " CSV の列 `states`（と状態ごとの足の数 `bars_<状態>`）・`history`・"
        "`holiday_candidate_pending`／`holiday_candidates`・`basis_plan_ids`。",
        "",
    ]
    lines += ["### 3.1 系列別（旧 → 新。件数 / 合計時間）", ""]
    lines += ["| 系列 | 旧 | 新 |", "|---|---|---|"]
    for symbol in rhg.SYMBOLS:
        for tf in rhg.TIMEFRAMES:
            old = old_merged.get((symbol, tf), [])
            new_gaps = new_merged.get((symbol, tf), [])
            lines.append(
                f"| {symbol} {tf} | {len(old)} / {_hours(old):.2f}h |"
                f" {len(new_gaps)} / {_hours(new_gaps):.2f}h |"
            )
    total_old = [g for gaps in old_merged.values() for g in gaps]
    total_new = [g for gaps in new_merged.values() for g in gaps]
    lines += [
        f"| **合計** | **{len(total_old)} / {_hours(total_old):.2f}h** |"
        f" **{len(total_new)} / {_hours(total_new):.2f}h** |",
        "",
    ]
    lines += ["### 3.2 年別（新。足の終端の年）", "", "| 年 | 件数 / 合計 |", "|---|---|"]
    by_year: dict[int, list[float]] = defaultdict(list)
    for row in rows:
        by_year[row["year_of_bar_end"]].append(row["duration_hours"])
    for year in sorted(by_year):
        lines.append(f"| {year} | {len(by_year[year])} / {sum(by_year[year]):.2f}h |")
    lines.append("")
    lines += [
        "### 3.3 状態別（新）",
        "",
        "状態ごとに列を分けて数える。1 つの区間に複数の状態の足があれば、その区間は各行に数える"
        "（区間の数の列の合計は区間の総数を超えうる）。比較できない記録を併記した足は、併記した"
        "状態のそれぞれに数える。",
        "",
        "| 状態 | その状態の足を含む区間 | 足の数 | 足の時間の合計 |",
        "|---|---|---|---|",
    ]
    for state in STATE_ORDER:
        column = f"bars_{state}"
        with_state = [row for row in rows if row[column]]
        bars = sum(row[column] for row in rows)
        hours = sum(
            row[column] * BAR_LENGTH[row["timeframe"]].total_seconds() / 3600 for row in rows
        )
        lines.append(
            f"| {STATE_LABELS[state]}（`{state}`） | {len(with_state)} | {bars} | {hours:.2f}h |"
        )
    mixed = [row for row in rows if "|" in row["states"]]
    unordered = sum(row["bars_with_unordered_records"] for row in rows)
    pending = [row for row in rows if row["holiday_candidate_pending"]]
    lines += [
        "",
        f"- 複数の状態の足を含む区間: {len(mixed)} / 区間の総数 {len(rows)}",
        f"- 比較できない記録を併記した足: {unordered} 本（CSV の `bars_with_unordered_records`）",
        f"- 休場の候補（保留）の区間と重なる残存欠落: {len(pending)} 区間 / "
        f"{sum(row['duration_hours'] for row in pending):.2f}h（D03 §3.4.2 の候補 "
        + "・".join(HOLIDAY_CANDIDATES)
        + "。候補 10 は 2021年クリスマスイブのUSDCHF欠落候補。状態とは別の印）",
        "",
    ]

    lines += ["## 4. 実行可能な連続期間", ""]
    old_all, old_usdjpy = _windows(old_merged, old_bounds)
    new_all, new_usdjpy = _windows(new_merged, new_bounds)
    for heading, windows in (
        ("20 系列すべてに欠落の無い連続区間の上位 5（新）", new_all),
        ("USDJPY 15 分足だけの上位 5（新）", new_usdjpy),
    ):
        lines += [
            f"### {heading}",
            "",
            "| 順位 | 始端（UTC） | 終端（UTC） | 日数 |",
            "|---|---|---|---|",
        ]
        lines += [
            f"| {rank} | {rhg.fmt_utc(s)} | {rhg.fmt_utc(e)} | {_days((s, e))} |"
            for rank, (s, e) in enumerate(windows[:5], start=1)
        ]
        lines.append("")
    lines += [
        "### 旧 snapshot との比較",
        "",
        "| 項目 | 旧 | 新 |",
        "|---|---|---|",
        f"| 20 系列の連続区間の数 | {len(old_all)} | {len(new_all)} |",
        f"| 20 系列の最長（日） | {_days(old_all[0]) if old_all else '—'} |"
        f" {_days(new_all[0]) if new_all else '—'} |",
        f"| USDJPY 15 分足の連続区間の数 | {len(old_usdjpy)} | {len(new_usdjpy)} |",
        f"| USDJPY 15 分足の最長（日） | {_days(old_usdjpy[0]) if old_usdjpy else '—'} |"
        f" {_days(new_usdjpy[0]) if new_usdjpy else '—'} |",
        "",
    ]

    lines += ["## 5. 再現", "", "```", command, "```", ""]
    lines.append(
        "戦略の成績（指標・レポート・`runs/`）は読んでいない。snapshot の manifest・補充分の"
        " manifest と検証記録・計画と取得記録だけを読んだ（D03 §14.2 の 7）。"
    )
    return "\n".join(lines) + "\n"


def write_outputs(
    csv_path: Path, rows: list[dict[str, Any]], report_path: Path, report: str
) -> None:
    """CSV と報告を排他的に作成する（既にあれば失敗し、上書きしない）。"""
    with csv_path.open("x", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(RESIDUAL_FIELDS), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    with report_path.open("x", encoding="utf-8") as handle:
        handle.write(report)


def reproduction_command(args: argparse.Namespace) -> str:
    """再現のコマンド（引数はシェル向けに引用する。空白や記号を含むパスでもそのまま動く）。"""
    return shlex.join(
        [
            "uv",
            "run",
            "python",
            "-m",
            "tools.ops.refill_report",
            "--snapshot-root",
            str(args.snapshot_root),
            "--snapshot-id",
            args.snapshot_id,
            "--previous-snapshot-id",
            args.previous_snapshot_id,
            "--candidates-snapshot-id",
            args.candidates_snapshot_id,
            "--refill-root",
            str(args.refill_root),
            "--out",
            str(args.out),
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--snapshot-root", type=Path, default=Path("data/snapshots"))
    parser.add_argument("--snapshot-id", required=True, help="新しい snapshot の識別子")
    parser.add_argument(
        "--previous-snapshot-id",
        required=True,
        help=(
            "比較する旧 snapshot の識別子（補充の計画の入力にした補正後の snapshot。新 snapshot と"
            "同じ補正規則のもの。D03 §14.15 の v1.19）"
        ),
    )
    parser.add_argument(
        "--candidates-snapshot-id",
        required=True,
        help=(
            "休場の候補区間を作る snapshot（補正後の欠落一覧の snapshot。新 snapshot と同じ補正規則"
            "のもの。D03 §3.4.2・§14.15 の v1.19、人間の決定 DST-5・DST-6）"
        ),
    )
    parser.add_argument("--refill-root", type=Path, default=Path("data/raw/market/refill"))
    parser.add_argument("--out", type=Path, required=True, help="報告と CSV の出力先ディレクトリ")
    args = parser.parse_args(argv)

    store = refill_store(args.refill_root)
    try:
        new = load_snapshot(args.snapshot_root, args.snapshot_id)
        old = load_snapshot(args.snapshot_root, args.previous_snapshot_id)
        candidates_snapshot = load_snapshot(args.snapshot_root, args.candidates_snapshot_id)
        refills = [load_refill(store, refill_id) for refill_id in new.refill_ids]
        chain = snapshot_chain(args.snapshot_root, store, args.snapshot_id)
    except ReportInputError as exc:
        print(f"報告の入力が読めない: {exc}", file=sys.stderr)
        return 1
    new_rule = correction_of(new)
    for label, other in (("旧 snapshot", old), ("休場の候補区間の snapshot", candidates_snapshot)):
        if correction_of(other) != new_rule:
            # 比べる表・旧 CSV・候補区間は補正後の snapshot のものを使う（D03 §14.15 の v1.19、
            # 人間の決定 DST-5・DST-6）。補正の前の snapshot から作った候補区間は印に使わない。
            print(
                f"{label} {other.snapshot_id} の時刻ラベルの補正規則が新 snapshot と違う。補正後の"
                " snapshot（新 snapshot と同じ補正規則のもの）を指定すること"
                "（D03 §14.15 の v1.19）",
                file=sys.stderr,
            )
            return 1
    collection = collect_records(
        args.snapshot_root, store, chain, frozenset(new.refill_ids), new_rule
    )
    new_merged, new_bounds = rhg.collect_gaps(new.payload)
    old_merged, old_bounds = rhg.collect_gaps(old.payload)
    candidates = candidate_intervals(rhg.collect_gaps(candidates_snapshot.payload)[0])
    rows = residual_rows(new_merged, collection, chain, candidates)
    report = render_report(
        old_id=args.previous_snapshot_id,
        new=new,
        candidates_id=args.candidates_snapshot_id,
        old_merged=old_merged,
        old_bounds=old_bounds,
        new_merged=new_merged,
        new_bounds=new_bounds,
        refills=refills,
        collection=collection,
        rows=rows,
        command=reproduction_command(args),
    )
    suffix = "" if new.manifest.is_approved else "_draft"
    csv_path = args.out / f"residual_gaps{suffix}.csv"
    report_path = args.out / f"refill_report{suffix}.md"
    existing = [path for path in (csv_path, report_path) if path.exists() or path.is_symlink()]
    if existing:
        print(
            "出力先に報告が既にある（上書きしない。どちらも書かなかった）: "
            + ", ".join(str(path) for path in existing),
            file=sys.stderr,
        )
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    write_outputs(csv_path, rows, report_path, report)
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
