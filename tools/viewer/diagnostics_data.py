"""研究の画面の「診断」のタブの材料（D48 §4・§7・§8。実装 PR 1: 材料の読み口とキャッシュ）。

戦略のページの「診断」のタブ（D48 §3。タブそのものは実装 PR 2）に出す、版ごと・組ごとの**要点の
値**と、**一番良い・悪い区分**と、診断が**無い・読めない理由**を作る。判定に使わない表示である
（D44 §5.1）。

- **読むもの**（D48 §8.1、前提の決定 11）: 版のディレクトリの診断のファイル
  （`search/trade_diagnostics_<組>.json`）を、評価の読み口 `fs_store.read_trade_diagnostics` で
  読み、結末記録（`experiment_outcome.json`。研究の画面のツールが既に読んでいる中身を受け取る）の
  診断のダイジェストと照合する。照合の決まりはレポートの書き手（`search_report.py` の
  `_trade_diagnostics_of`）と同じ。独自の読み手を作らず、`report.md` の文からも値を取り出さない。
- **呼ぶ評価の名前は読み口と型と照合だけ**（D48 §8.2）: 書く口（`write_trade_diagnostics`）・
  計算（`build_trade_diagnostics` など）・判定の関数は呼ばない（`tests/unit/tools/
  test_d48_diagnostics_data.py` が import を確かめる）。評価の側（`src/`）は変えない。
- **計算し直さない**（D48 §4.1、前提の決定 7）: 値は診断のファイルにある値だけを写す。新しい割合・
  差・合計は作らない。例外は件数の数え（R が決まらない取引の件数 = 対象の件数 − R が決まる件数、
  区分の数 N と選ぶ対象にした区分の数 M）と、一番良い・悪い区分を選ぶための大小の比べだけ。
- **件数の守り**（前提の決定 8）: 値を出すかは評価の側の印（`r_values_shown` など）に従い、ここで
  30 という数を持たない（下限は評価の側の定数 `MIN_SEGMENT_TRADES` だけが正本）。
- **一番良い・悪い区分**（決定 D48-2、前提の決定 17〜23）: 組ごとに、時間帯・向き・曜日の 3 つの
  表（決済の理由の表は入れない）をまたいで、1 件あたり平均（R）が一番大きい区分と一番小さい区分を
  選ぶ。平均（R）を出せる区分（R が決まる取引が下限以上）だけが対象。同じ値はすべて出す。対象が
  2 つ未満なら選ばない。
- **無い・読めない理由**（D48 §7.1、前提の決定 10）: 組ごとに決める。途中で止まった（結末記録が
  無い）・実装の前に実行した・読めない（記録と合わない）・出せなかった・一部だけある・候補の組を
  実行していない（D68 §3.3）。理由の文に保存先のパスを出さない。
- **キャッシュ**（D48 §8.3、前提の決定 12）: 読む時間を抑えるため、版ごと・組ごとの材料の
  小さなキャッシュを画面のフォルダ（`runs/viewer/` か写しの画面の `runs/viewer_store/runs/viewer/`。
  版管理の外）の `diagnostics_cache.json` に置く。鍵は「版のディレクトリ・組・記録のダイジェスト・
  診断のファイルの有無とバイト列の SHA-256・キャッシュの形の版・診断のファイルの形の版・診断の版・
  件数の下限」で、鍵がすべて同じときだけキャッシュを使う。作り直しのたびにファイルの有無と SHA-256
  を確かめる。キャッシュが無い・壊れているときは読み直すだけで、画面を止めない（D48 §7.2 の E7）。
  読めて記録と合った組だけをキャッシュに入れ、読み直しが長いときは途中でも書く（D48 §9.4 の仮置き
  P5・P7）。キャッシュには成績の値が入るので、版管理・司令塔や人間向けの文書に出さない（ADR-0041）。
- **費用の前提**（D48 第9.6節）: 版が固定の幅で計算したか、時刻で変わる幅の表で計算したかを、結末
  記録の印・実験設定の欄・レポートの「混ざっている」の行の有無から決める（`cost_premise`）。値は
  読まず、キャッシュにも入れない。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Any, Final

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.refs import ContentDigest
from odyssey_fx.evaluation.adapters.fs_store import (
    read_trade_diagnostics,
    search_directory,
    trade_diagnostics_name,
)
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus, SpreadTableMark
from odyssey_fx.evaluation.domain.trade_diagnostics import (
    DIAGNOSTICS_VERSION,
    MIN_SEGMENT_TRADES,
    TRADE_DIAGNOSTICS_SCHEMA_VERSION,
    CostRowKind,
    TradeDiagnosticsReport,
    TradeDiagnosticsStatus,
    trade_diagnostics_digest,
)
from odyssey_fx.evaluation.domain.trade_excursions import (
    MAE_THRESHOLDS_R,
    ExcursionGroup,
    ExcursionStatus,
)
from odyssey_fx.evaluation.domain.trade_segments import SegmentKind, SegmentStatus, TradingWeekday
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant

__all__ = [
    "CACHE_FILE",
    "CACHE_FORMAT_VERSION",
    "CHECKPOINT_SECONDS",
    "PICKED_KINDS",
    "REASON_BAD_RECORD",
    "REASON_FILE_MISSING",
    "REASON_MISMATCH",
    "REASON_NO_DIGEST",
    "CostPoints",
    "CostPremise",
    "DiagnosticsCache",
    "DiagnosticsState",
    "DiagnosticsSummary",
    "ExcursionPoints",
    "Guarded",
    "Missing",
    "PickedSegment",
    "PostEntryPoint",
    "SegmentPicks",
    "VariantDiagnostics",
    "VersionDiagnostics",
    "cache_path",
    "candidate_not_run",
    "cost_premise",
    "read_version_diagnostics",
    "rejected_by_policy",
]

#: キャッシュのファイルの名前（画面のフォルダの直下。手元の画面と写しの画面で別のファイル）。
CACHE_FILE: Final = "diagnostics_cache.json"

#: キャッシュの形の版（D48 の前提の決定 12）。要点の行の定義（このモジュールが写す値）を変えたら
#: 上げる。
CACHE_FORMAT_VERSION: Final = 1

#: 読み直しが続くときに、キャッシュを途中で書く間隔（秒）。研究の画面の作り直しは 1 回 240 秒で
#: 止められる（`progress_page.REBUILD_TIMEOUT_SECONDS`）ので、止められても読んだ分を次の回に使う。
CHECKPOINT_SECONDS: Final = 30.0

#: 一番良い・悪い区分を選ぶ表（前提の決定 19。決済の理由の表は入れない）。並びは表の順。
PICKED_KINDS: Final[tuple[SegmentKind, ...]] = (
    SegmentKind.SESSION,
    SegmentKind.SIDE,
    SegmentKind.WEEKDAY,
)

#: 0 件なら表に出さない区分（D44 の前提の決定（PR 3 の仮置き 4）。レポートの書き手と同じ決まり）。
#: 区分の数 N は、レポートの表に出した行だけを数える（D48 §4.5）。決済の理由の表の「記録なし」は
#: 選ぶ表に入らないので、ここには土・日だけを置く。
_HIDDEN_WHEN_EMPTY: Final[frozenset[str]] = frozenset(
    {TradingWeekday.SATURDAY.value, TradingWeekday.SUNDAY.value}
)

#: 勝った取引のうち最大含み損がこの R 以上の割合を要点に出す（D48 の前提の決定 6。D44 §4.1 の
#: 行 6 の「1 R 近く」に一番近い D44 の刻み）。どの割合かは評価の側の境目の並びから引く。
_MAE_SHARE_THRESHOLD_R: Final = Decimal("0.75")


# --- 材料の型 -----------------------------------------------------------------------------


class DiagnosticsState(Enum):
    """組 1 つの診断の表示の状態（D48 §7.1・§7.2 の T1〜T5）。

    T0（タブを押せない版。レポートが無い）は呼ぶ側が決めるので、ここには来ない。
    """

    #: T1 途中で止まった（結末記録が無い）。
    STOPPED = "STOPPED"
    #: T2 取引の診断を作るようになる前に実行した版（記録にダイジェストが無く、ファイルも無い）。
    BEFORE = "BEFORE"
    #: T4 読めない・記録と合わない。
    UNREADABLE = "UNREADABLE"
    #: T5 出せなかった（ファイルの中で「出せない（理由）」）。
    UNAVAILABLE = "UNAVAILABLE"
    #: 候補の組を実行していない（標準の組が満たさなかった版。D68 §3.3）。
    NOT_RUN = "NOT_RUN"
    #: T3 要点を出す（一部の表だけ無いこともある。`Missing`）。
    AVAILABLE = "AVAILABLE"


@dataclass(frozen=True, slots=True)
class Guarded:
    """件数の守りを当てた 1 つの値（前提の決定 8）。

    `shown` が偽なら「件数が少ない」と出す（値を出さない）。真で `value` が `None` なら「値なし」。
    `value` は診断のファイルの値そのもの（丸めない。表示の丸めは画面の側。負の値の赤い文字も
    この値の符号で決める。D48 §4.3）。
    """

    shown: bool
    value: Decimal | None


@dataclass(frozen=True, slots=True)
class Missing:
    """要点の一部の表が無いこと（D48 §7.1 の「一部だけある」）。

    `old_form` が真なら古い形の版（1・2）で表が無い（「この版には無い表です（実装の前の形）」）。
    偽なら表ごとに「出せない」で、`reason` がファイルの中の理由。
    """

    old_form: bool
    reason: str | None

    @property
    def message(self) -> str:
        """要点の該当の行に出す文（D48 §7.1）。"""
        if self.old_form:
            return "この版には無い表です（実装の前の形）"
        return f"この値は出せませんでした（{self.reason}）"


@dataclass(frozen=True, slots=True)
class CostPoints:
    """要点の行 1「費用で負けたか」の値（D48 §4.3。費用の表の `GROSS`・`NET` の行）。"""

    trade_count: int
    r_count: int
    flipped_count: int
    #: 合計（円）の通貨（費用の表の合計の通貨。合計が無ければ `None`）。
    currency: str | None
    gross_total: Guarded
    gross_mean_r: Guarded
    net_total: Guarded
    net_mean_r: Guarded


@dataclass(frozen=True, slots=True)
class PostEntryPoint:
    """要点の行 3 の 1 つの時点（全取引の行だけ。前提の決定 6）。"""

    horizon_minutes: int
    measured_count: int
    r_count: int
    mean_r: Guarded
    favorable_share: Guarded


@dataclass(frozen=True, slots=True)
class ExcursionPoints:
    """要点の行 2・3・4 の値（最大含み益と最大含み損の表と、エントリーの後の値動きの表）。"""

    win_count: int
    win_r_count: int
    loss_count: int
    loss_r_count: int
    #: 最大含み益が 1 R 以上に届いたのに負けた取引の件数と、R が決まる負けの取引に対する割合。
    reached_loss_count: int
    reached_loss_share: Guarded
    win_mfe_median_r: Guarded
    loss_mfe_median_r: Guarded
    win_mae_median_r: Guarded
    loss_mae_median_r: Guarded
    #: 勝った取引のうち最大含み損が 0.75 R 以上の割合。
    win_mae_share: Guarded
    post_entry: tuple[PostEntryPoint, ...]


@dataclass(frozen=True, slots=True)
class PickedSegment:
    """選ばれた区分 1 つ（区分の表の行の値をそのまま写す）。"""

    kind: SegmentKind
    key: str
    mean_r: Decimal
    r_count: int
    trade_count: int


@dataclass(frozen=True, slots=True)
class SegmentPicks:
    """組 1 つの一番良い・悪い区分（決定 D48-2、前提の決定 17〜23）。

    `total` は 3 つの表に出した区分の数 N、`eligible` はそのうち平均（R）を出せる区分の数 M。
    `eligible` が 2 未満なら選ばない（`best` と `worst` は空。前提の決定 22）。同じ値の区分は
    すべて並べる（前提の決定 21。選べる区分がすべて同じ値なら、`best` と `worst` は同じ区分の
    並び）。
    """

    total: int
    eligible: int
    best: tuple[PickedSegment, ...]
    worst: tuple[PickedSegment, ...]

    @property
    def enough(self) -> bool:
        """選べる区分が 2 つ以上あるか。"""
        return self.eligible >= 2


@dataclass(frozen=True, slots=True)
class DiagnosticsSummary:
    """組 1 つの要点の材料（状態が `AVAILABLE` の組だけ）。"""

    schema_version: int
    diagnostics_version: int
    folds: tuple[int, ...]
    costs: CostPoints
    excursions: ExcursionPoints | Missing
    segments: SegmentPicks | Missing

    @property
    def r_unavailable_count(self) -> int:
        """R が決まらない取引の件数（= 対象の件数 − R が決まる件数。前提の決定 7 の数え）。"""
        return self.costs.trade_count - self.costs.r_count


#: 状態ごとのタブの中の文（D48 §7.1、前提の決定 10）。
_STATE_MESSAGES: Final[Mapping[DiagnosticsState, str]] = {
    DiagnosticsState.STOPPED: "この版は途中で止まったので、取引の診断はありません。",
    DiagnosticsState.BEFORE: (
        "この版は、取引の診断を作るようになる前に実行した版です。過去の版の診断は作り直しません"
        "（人間の決定）。判定と『結果』は変わりません。"
    ),
    DiagnosticsState.UNREADABLE: (
        "取引の診断のファイルを読めません（{reason}）。判定は変わりません。"
    ),
    DiagnosticsState.UNAVAILABLE: (
        "この版の取引の診断は出せませんでした（{reason}）。判定は変わりません。"
    ),
    DiagnosticsState.NOT_RUN: "標準の組が満たさなかったので、候補の組は実行していません。",
}


@dataclass(frozen=True, slots=True)
class VariantDiagnostics:
    """組 1 つの診断の表示の材料（状態・理由・要点）。"""

    variant: Variant
    state: DiagnosticsState
    reason: str | None = None
    summary: DiagnosticsSummary | None = None

    @property
    def message(self) -> str | None:
        """状態の文（D48 §7.1）。要点を出す組は `None`。"""
        template = _STATE_MESSAGES.get(self.state)
        return None if template is None else template.format(reason=self.reason)


@dataclass(frozen=True, slots=True)
class VersionDiagnostics:
    """版 1 つの診断の表示の材料（組の順 = 標準 → 候補）。状態は組ごとに決める（D48 §7.1）。"""

    variants: tuple[VariantDiagnostics, ...]

    def of(self, variant: Variant) -> VariantDiagnostics:
        """組 `variant` の材料。"""
        for item in self.variants:
            if item.variant is variant:
                return item
        raise KeyError(variant)

    @property
    def shared_message(self) -> str | None:
        """両方の組が同じ「無い」状態（途中で止まった・実装の前）のときだけ、タブの中の 1 文。"""
        states = {item.state for item in self.variants}
        if len(states) == 1 and states <= {DiagnosticsState.STOPPED, DiagnosticsState.BEFORE}:
            return self.variants[0].message
        return None


# --- 費用の前提（D48 第9.6節）---------------------------------------------------------------------


class CostPremise(Enum):
    """版 1 つの費用の前提（D48 第9.6節の見分け方の表）。"""

    #: 固定の幅。注記を出さない。
    FIXED = "FIXED"
    #: 時刻で変わる幅の表。
    TIME_TABLE = "TIME_TABLE"
    #: 表を使った実行と固定の幅の実行が混ざっている。
    MIXED = "MIXED"
    #: 設定と記録が食い違うか、記録の欄を読めない。
    UNKNOWN = "UNKNOWN"


#: レポートの「7. 比較の前提」の節と、混ざっている版だけに出る行（レポートの書き手
#: `search_report._spread_table_basis_lines` と同じ字句。字句が変わったら
#: `tests/unit/evaluation/test_spread_table_evaluation.py` のテストが落ちる）。本数は読まない。
_BASIS_SECTION: Final = "## 7. 比較の前提"
_MIXED_LINE: Final = re.compile(
    r"- 表を使った run \d+ 本と、固定の幅の run \d+ 本が混ざっている"
    r"（同じ版の中で費用の前提が違う）。"
)


def _reports_mixed_runs(report: str) -> bool:
    in_section = False
    for line in report.splitlines():
        if line.startswith("## "):
            in_section = line.rstrip() == _BASIS_SECTION
        elif in_section and _MIXED_LINE.fullmatch(line):
            return True
    return False


def _marked_table(outcome: Mapping[str, Any]) -> str | None:
    """結末記録の印の表の版。形が違えば `KernelValueError`（検査は評価の側の型と同じ）。"""
    if "spread_table" not in outcome:
        return None
    entry = outcome["spread_table"]
    if not isinstance(entry, Mapping) or set(entry) != {"version_id", "fill_count"}:
        raise KernelValueError("spread_table must have exactly version_id and fill_count")
    return SpreadTableMark(
        version_id=entry["version_id"], fill_count=entry["fill_count"]
    ).version_id


def _configured_table(experiment: Mapping[str, Any]) -> str | None:
    """実験設定の最上位の `spread_table` の表の版。読めない形なら `KernelValueError`。"""
    if "spread_table" not in experiment:
        return None
    entry = experiment["spread_table"]
    version = entry.get("version_id") if isinstance(entry, Mapping) else None
    if not isinstance(version, str):
        raise KernelValueError("the experiment's spread_table has no version_id")
    return version


def cost_premise(
    outcome: Mapping[str, Any] | None, experiment: Mapping[str, Any], report: str
) -> CostPremise:
    """版の費用の前提（D48 第9.6節の表）。食い違い・読めない欄は固定の幅と見なさない。"""
    try:
        marked = _marked_table(outcome or {})
        configured = _configured_table(experiment)
    except KernelValueError:
        return CostPremise.UNKNOWN
    mixed = _reports_mixed_runs(report)
    if marked != configured or (marked is None and mixed):
        return CostPremise.UNKNOWN
    if marked is None:
        return CostPremise.FIXED
    return CostPremise.MIXED if mixed else CostPremise.TIME_TABLE


# --- 理由の文（保存先のパスを出さない。D48 §7.1）-------------------------------------------------

#: 読めない・記録と合わない理由（D48 §7.1 の「読めない・記録と合わない」の行と §7.2 の T4）。
REASON_FILE_MISSING: Final = "記録にダイジェストがあるのに、ファイルが無い"
REASON_NO_DIGEST: Final = "記録にダイジェストが無いのに、ファイルがある"
REASON_MISMATCH: Final = "ファイルが記録のダイジェストと一致しない（書き換わった）"
REASON_BAD_RECORD: Final = "記録の診断のダイジェストの欄を読めない"
_REASON_READ: Final = "読み口が受け付けない: {detail}"

#: 理由の文の中の版のディレクトリの代わりの文字。
_DIRECTORY_MARK: Final = "<版のディレクトリ>"


def _scrub(text: str, directory: Path) -> str:
    """読み口の理由から版のディレクトリのパスを除く（レポートの書き手の `_scrub` と同じ考え方）。"""
    forms = {str(directory), str(directory.absolute())}
    try:
        forms.add(str(directory.resolve()))
    except OSError:
        pass
    for form in sorted(forms, key=len, reverse=True):
        if form and form != ".":
            text = text.replace(form, _DIRECTORY_MARK)
    return text


# --- 診断のファイルから要点の材料を写す（計算し直さない）------------------------------------


def _money_value(value: Any) -> Decimal | None:
    return None if value is None else value.amount


def _cost_points(report: TradeDiagnosticsReport) -> CostPoints:
    costs = report.costs
    if costs is None:  # pragma: no cover - AVAILABLE の成果物は項目 1 の表を持つ（評価の側の型）
        raise KernelValueError("an available trade diagnostics report carries item 1")
    rows = {row.kind: row for row in costs.rows}
    gross, net = rows[CostRowKind.GROSS], rows[CostRowKind.NET]
    currency = next((str(row.total.currency) for row in costs.rows if row.total is not None), None)
    return CostPoints(
        trade_count=costs.trade_count,
        r_count=costs.r_count,
        flipped_count=costs.flipped_count,
        currency=currency,
        gross_total=Guarded(costs.totals_shown, _money_value(gross.total)),
        gross_mean_r=Guarded(costs.r_values_shown, gross.mean_r),
        net_total=Guarded(costs.totals_shown, _money_value(net.total)),
        net_mean_r=Guarded(costs.r_values_shown, net.mean_r),
    )


def _excursion_points(report: TradeDiagnosticsReport) -> ExcursionPoints | Missing:
    excursions = report.excursions
    if excursions is None:
        return Missing(old_form=True, reason=None)
    tables = excursions.tables
    if excursions.status is ExcursionStatus.UNAVAILABLE or tables is None:
        return Missing(old_form=False, reason=excursions.reason)
    segments = {segment.group: segment for segment in tables.segments}
    win, loss = segments[ExcursionGroup.WIN], segments[ExcursionGroup.LOSS]
    # 境目の並びに 0.75 R が無くなったら（評価の側の改訂）、値を作らず「値なし」にする。
    index = (
        MAE_THRESHOLDS_R.index(_MAE_SHARE_THRESHOLD_R)
        if _MAE_SHARE_THRESHOLD_R in MAE_THRESHOLDS_R
        else None
    )
    win_mae = None if win.mae_shares is None or index is None else win.mae_shares[index]
    return ExcursionPoints(
        win_count=win.trade_count,
        win_r_count=win.r_count,
        loss_count=loss.trade_count,
        loss_r_count=loss.r_count,
        reached_loss_count=tables.mfe_reached_loss_count,
        # 割合の分母は R が決まる負けの取引で、その件数の守りは負けの行の印と同じ（評価の側の
        # `excursion_tables` が同じ件数で守る）。
        reached_loss_share=Guarded(loss.r_values_shown, tables.mfe_reached_loss_share),
        win_mfe_median_r=Guarded(win.r_values_shown, win.mfe_median_r),
        loss_mfe_median_r=Guarded(loss.r_values_shown, loss.mfe_median_r),
        win_mae_median_r=Guarded(win.r_values_shown, win.mae_median_r),
        loss_mae_median_r=Guarded(loss.r_values_shown, loss.mae_median_r),
        win_mae_share=Guarded(win.r_values_shown, win_mae),
        post_entry=tuple(
            PostEntryPoint(
                horizon_minutes=row.horizon_minutes,
                measured_count=row.measured_count,
                r_count=row.r_count,
                mean_r=Guarded(row.r_values_shown, row.mean_r),
                favorable_share=Guarded(row.counts_shown, row.favorable_share),
            )
            for row in tables.post_entry
            if row.group is ExcursionGroup.ALL
        ),
    )


def _segment_picks(report: TradeDiagnosticsReport) -> SegmentPicks | Missing:
    segments = report.segments
    if segments is None:
        return Missing(old_form=True, reason=None)
    if segments.status is SegmentStatus.UNAVAILABLE or segments.tables is None:
        return Missing(old_form=False, reason=segments.reason)
    candidates = [
        PickedSegment(
            kind=table.kind,
            key=row.key,
            mean_r=row.mean_r,
            r_count=row.r_count,
            trade_count=row.trade_count,
        )
        for table in segments.tables
        if table.kind in PICKED_KINDS
        for row in table.rows
        if row.r_values_shown and row.mean_r is not None
    ]
    total = sum(
        1
        for table in segments.tables
        if table.kind in PICKED_KINDS
        for row in table.rows
        if row.trade_count or row.key not in _HIDDEN_WHEN_EMPTY
    )
    if len(candidates) < 2:
        return SegmentPicks(total=total, eligible=len(candidates), best=(), worst=())
    # 大小の比べだけ（値は作らない。前提の決定 7 の例外）。同じ値はすべて出す（前提の決定 21）。
    top = max(item.mean_r for item in candidates)
    bottom = min(item.mean_r for item in candidates)
    return SegmentPicks(
        total=total,
        eligible=len(candidates),
        best=tuple(item for item in candidates if item.mean_r == top),
        worst=tuple(item for item in candidates if item.mean_r == bottom),
    )


def _summary(report: TradeDiagnosticsReport) -> DiagnosticsSummary:
    return DiagnosticsSummary(
        schema_version=report.schema_version,
        diagnostics_version=report.diagnostics_version,
        folds=report.folds,
        costs=_cost_points(report),
        excursions=_excursion_points(report),
        segments=_segment_picks(report),
    )


def _from_report(variant: Variant, report: TradeDiagnosticsReport) -> VariantDiagnostics:
    if report.status is TradeDiagnosticsStatus.UNAVAILABLE:
        return VariantDiagnostics(variant, DiagnosticsState.UNAVAILABLE, reason=report.reason)
    return VariantDiagnostics(variant, DiagnosticsState.AVAILABLE, summary=_summary(report))


# --- キャッシュ（前提の決定 12）---------------------------------------------------------------


def cache_path(screen_dir: Path) -> Path:
    """画面のフォルダ（一覧のページ `index.html` のフォルダ）のキャッシュのファイル。"""
    return screen_dir / CACHE_FILE


def _cache_key(
    directory: Path, variant: Variant, recorded: str | None, file_sha256: str | None
) -> dict[str, Any]:
    """キャッシュの鍵（前提の決定 12）。版は評価の側の定数から取る（数を直書きしない）。"""
    return {
        "directory": str(directory.absolute()),
        "variant": variant.value,
        "recorded_digest": recorded,
        "file_sha256": file_sha256,
        "cache_format": CACHE_FORMAT_VERSION,
        "schema_version": TRADE_DIAGNOSTICS_SCHEMA_VERSION,
        "diagnostics_version": DIAGNOSTICS_VERSION,
        "min_trades": MIN_SEGMENT_TRADES,
    }


def _entry_name(key: Mapping[str, Any]) -> str:
    return f"{key['directory']}\n{key['variant']}"


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _decimal_of(value: object) -> Decimal | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("a cached decimal is a string")
    return Decimal(value)


def _int_of(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("a cached count is an int")
    return value


def _guarded_payload(value: Guarded) -> list[Any]:
    return [value.shown, _decimal_text(value.value)]


def _guarded_of(payload: object) -> Guarded:
    if not isinstance(payload, list) or len(payload) != 2 or not isinstance(payload[0], bool):
        raise TypeError("a cached guarded value is [shown, value]")
    return Guarded(payload[0], _decimal_of(payload[1]))


def _missing_payload(value: Missing) -> dict[str, Any]:
    return {"missing": True, "old_form": value.old_form, "reason": value.reason}


def _missing_of(payload: Mapping[str, Any]) -> Missing:
    old_form, reason = payload["old_form"], payload["reason"]
    if not isinstance(old_form, bool) or not (reason is None or isinstance(reason, str)):
        raise TypeError("a cached missing part is {old_form, reason}")
    return Missing(old_form, reason)


_COST_GUARDED: Final = ("gross_total", "gross_mean_r", "net_total", "net_mean_r")
_COST_COUNTS: Final = ("trade_count", "r_count", "flipped_count")
_EXCURSION_GUARDED: Final = (
    "reached_loss_share",
    "win_mfe_median_r",
    "loss_mfe_median_r",
    "win_mae_median_r",
    "loss_mae_median_r",
    "win_mae_share",
)
_EXCURSION_COUNTS: Final = (
    "win_count",
    "win_r_count",
    "loss_count",
    "loss_r_count",
    "reached_loss_count",
)


def _summary_payload(summary: DiagnosticsSummary) -> dict[str, Any]:
    costs = summary.costs
    excursions: dict[str, Any]
    if isinstance(summary.excursions, Missing):
        excursions = _missing_payload(summary.excursions)
    else:
        found = summary.excursions
        excursions = {name: getattr(found, name) for name in _EXCURSION_COUNTS}
        excursions.update(
            {name: _guarded_payload(getattr(found, name)) for name in _EXCURSION_GUARDED}
        )
        excursions["post_entry"] = [
            {
                "horizon_minutes": point.horizon_minutes,
                "measured_count": point.measured_count,
                "r_count": point.r_count,
                "mean_r": _guarded_payload(point.mean_r),
                "favorable_share": _guarded_payload(point.favorable_share),
            }
            for point in found.post_entry
        ]
    segments: dict[str, Any]
    if isinstance(summary.segments, Missing):
        segments = _missing_payload(summary.segments)
    else:
        picks = summary.segments

        def picked(items: Sequence[PickedSegment]) -> list[dict[str, Any]]:
            return [
                {
                    "kind": item.kind.value,
                    "key": item.key,
                    "mean_r": str(item.mean_r),
                    "r_count": item.r_count,
                    "trade_count": item.trade_count,
                }
                for item in items
            ]

        segments = {
            "total": picks.total,
            "eligible": picks.eligible,
            "best": picked(picks.best),
            "worst": picked(picks.worst),
        }
    return {
        "schema_version": summary.schema_version,
        "diagnostics_version": summary.diagnostics_version,
        "folds": list(summary.folds),
        "costs": {
            **{name: getattr(costs, name) for name in _COST_COUNTS},
            "currency": costs.currency,
            **{name: _guarded_payload(getattr(costs, name)) for name in _COST_GUARDED},
        },
        "excursions": excursions,
        "segments": segments,
    }


def _picked_of(payload: object) -> tuple[PickedSegment, ...]:
    if not isinstance(payload, list):
        raise TypeError("cached picked segments are a list")
    found: list[PickedSegment] = []
    for item in payload:
        mean_r = _decimal_of(item["mean_r"])
        if mean_r is None or not isinstance(item["key"], str):
            raise TypeError("a cached picked segment has a key and a mean")
        found.append(
            PickedSegment(
                kind=SegmentKind(item["kind"]),
                key=item["key"],
                mean_r=mean_r,
                r_count=_int_of(item["r_count"]),
                trade_count=_int_of(item["trade_count"]),
            )
        )
    return tuple(found)


def _summary_of(payload: Mapping[str, Any]) -> DiagnosticsSummary:
    costs = payload["costs"]
    currency = costs["currency"]
    if not (currency is None or isinstance(currency, str)):
        raise TypeError("a cached currency is a string")
    cost_points = CostPoints(
        trade_count=_int_of(costs["trade_count"]),
        r_count=_int_of(costs["r_count"]),
        flipped_count=_int_of(costs["flipped_count"]),
        currency=currency,
        gross_total=_guarded_of(costs["gross_total"]),
        gross_mean_r=_guarded_of(costs["gross_mean_r"]),
        net_total=_guarded_of(costs["net_total"]),
        net_mean_r=_guarded_of(costs["net_mean_r"]),
    )
    raw = payload["excursions"]
    excursions: ExcursionPoints | Missing
    if raw.get("missing"):
        excursions = _missing_of(raw)
    else:
        excursions = ExcursionPoints(
            win_count=_int_of(raw["win_count"]),
            win_r_count=_int_of(raw["win_r_count"]),
            loss_count=_int_of(raw["loss_count"]),
            loss_r_count=_int_of(raw["loss_r_count"]),
            reached_loss_count=_int_of(raw["reached_loss_count"]),
            reached_loss_share=_guarded_of(raw["reached_loss_share"]),
            win_mfe_median_r=_guarded_of(raw["win_mfe_median_r"]),
            loss_mfe_median_r=_guarded_of(raw["loss_mfe_median_r"]),
            win_mae_median_r=_guarded_of(raw["win_mae_median_r"]),
            loss_mae_median_r=_guarded_of(raw["loss_mae_median_r"]),
            win_mae_share=_guarded_of(raw["win_mae_share"]),
            post_entry=tuple(
                PostEntryPoint(
                    horizon_minutes=_int_of(point["horizon_minutes"]),
                    measured_count=_int_of(point["measured_count"]),
                    r_count=_int_of(point["r_count"]),
                    mean_r=_guarded_of(point["mean_r"]),
                    favorable_share=_guarded_of(point["favorable_share"]),
                )
                for point in raw["post_entry"]
            ),
        )
    raw_segments = payload["segments"]
    segments: SegmentPicks | Missing
    if raw_segments.get("missing"):
        segments = _missing_of(raw_segments)
    else:
        segments = SegmentPicks(
            total=_int_of(raw_segments["total"]),
            eligible=_int_of(raw_segments["eligible"]),
            best=_picked_of(raw_segments["best"]),
            worst=_picked_of(raw_segments["worst"]),
        )
    return DiagnosticsSummary(
        schema_version=_int_of(payload["schema_version"]),
        diagnostics_version=_int_of(payload["diagnostics_version"]),
        folds=tuple(_int_of(fold) for fold in payload["folds"]),
        costs=cost_points,
        excursions=excursions,
        segments=segments,
    )


def _value_payload(value: VariantDiagnostics) -> dict[str, Any]:
    return {
        "state": value.state.value,
        "reason": value.reason,
        "summary": None if value.summary is None else _summary_payload(value.summary),
    }


def _value_of(variant: Variant, payload: Mapping[str, Any]) -> VariantDiagnostics:
    state = DiagnosticsState(payload["state"])
    if state not in (DiagnosticsState.AVAILABLE, DiagnosticsState.UNAVAILABLE):
        raise ValueError("only the read states are cached")
    reason = payload["reason"]
    if not (reason is None or isinstance(reason, str)):
        raise TypeError("a cached reason is a string")
    summary = payload["summary"]
    if (state is DiagnosticsState.AVAILABLE) != (summary is not None):
        raise ValueError("an available state carries a summary")
    return VariantDiagnostics(
        variant=variant,
        state=state,
        reason=reason,
        summary=None if summary is None else _summary_of(summary),
    )


#: キャッシュの中身が思った形でないときの例外（読めないキャッシュは使わない。D48 §7.2 の E7）。
_CACHE_ERRORS: Final = (KeyError, TypeError, ValueError, AttributeError, InvalidOperation)


class DiagnosticsCache:
    """版ごと・組ごとの材料のキャッシュ（前提の決定 12）。

    `path` が `None` ならキャッシュを使わない（毎回読む）。キャッシュのファイルが無い・壊れている
    ときは空のキャッシュから始める（画面を止めない。D48 §7.2 の E7）。`save` は、この作り直しで
    使った（引いた・足した）項目だけを書く（消えた版の項目を残さない）。
    """

    def __init__(self, path: Path | None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.path = path
        self._entries: dict[str, Any] = {}
        self._used: dict[str, Any] = {}
        self._clock = clock
        self._last_write = clock()
        self.hits = 0
        self.misses = 0
        if path is None:
            return
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if (
            isinstance(loaded, dict)
            and loaded.get("cache_format") == CACHE_FORMAT_VERSION
            and isinstance(loaded.get("entries"), dict)
        ):
            self._entries = loaded["entries"]

    def lookup(self, key: Mapping[str, Any], variant: Variant) -> VariantDiagnostics | None:
        """鍵がすべて同じ項目があればその材料、無ければ `None`。"""
        name = _entry_name(key)
        entry = self._entries.get(name)
        if not isinstance(entry, dict) or entry.get("key") != dict(key):
            self.misses += 1
            return None
        try:
            value = _value_of(variant, entry["value"])
        except _CACHE_ERRORS:
            self.misses += 1
            return None
        self._used[name] = entry
        self.hits += 1
        return value

    def store(self, key: Mapping[str, Any], value: VariantDiagnostics) -> None:
        """材料をキャッシュに足す。

        前に書いてから `CHECKPOINT_SECONDS` 秒たっていれば、途中のキャッシュを書く（作り直しが
        時間の上限で止められても、読んだ分を次の回に使える）。途中のキャッシュは、まだ引いていない
        前の項目も残す（消えた版の項目を除くのは最後の `save` だけ）。
        """
        self._used[_entry_name(key)] = {"key": dict(key), "value": _value_payload(value)}
        if self.path is not None and self._clock() - self._last_write >= CHECKPOINT_SECONDS:
            self._write({**self._entries, **self._used})

    def save(self) -> None:
        """この作り直しで使った項目だけを書く（作り直しの最後に呼ぶ）。"""
        self._write(self._used)

    def _write(self, entries: Mapping[str, Any]) -> None:
        """一時の名前に書いてから置き換える。

        書けない（フォルダに書く権限が無い・ディスクが一杯など）ときはキャッシュを書かずに続ける。
        キャッシュは読む時間を抑えるためだけのもので、書けなくても画面は作れる（次の回は
        読み直すだけ。D48 §7.2 の E7 と同じ扱い）。
        """
        if self.path is None:
            return
        self._last_write = self._clock()
        text = json.dumps(
            {"cache_format": CACHE_FORMAT_VERSION, "entries": dict(entries)},
            ensure_ascii=False,
            sort_keys=True,
        )
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(prefix=f".{CACHE_FILE}.", dir=self.path.parent)
        except OSError:
            return
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(text)
            os.replace(temp, self.path)
        except BaseException as exc:
            Path(temp).unlink(missing_ok=True)
            if not isinstance(exc, OSError):
                raise


# --- 読む（D48 §7.1・§8.1）---------------------------------------------------------------------


def _recorded_digests(outcome: Mapping[str, Any]) -> dict[str, str] | None:
    """結末記録の組ごとの診断のダイジェスト（16 進）。欄が無ければ空、形が違えば `None`。

    評価の側の結末記録の読み口と同じ決まりで受け付ける: 項目は組とダイジェストの 2 つだけ、組は
    知っている組、ダイジェストは SHA-256 の 16 進 64 文字（`ContentDigest` の検査）、同じ組は
    1 回だけ（重複を後勝ちにしない）。どれかに外れれば欄全体を読めない（両方の組を「読めない」）。
    """
    entries = outcome.get("trade_diagnostics")
    if entries is None:
        return {}
    if not isinstance(entries, list):
        return None
    known = {variant.value for variant in VARIANTS}
    found: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"variant", "digest"}:
            return None
        variant, value = entry["variant"], entry["digest"]
        if not isinstance(variant, str) or variant not in known or variant in found:
            return None
        try:
            found[variant] = ContentDigest.sha256(value).hex
        except KernelValueError:
            return None
    return found


def rejected_by_policy(outcome: Mapping[str, Any]) -> bool:
    """実行する前の検査で棄却された版の結末記録か（計算をしていないので、取引の診断は無い。
    D48 §7.1）。"""
    return outcome.get("status") == ExperimentStatus.REJECTED_BY_POLICY.value


def candidate_not_run(outcome: Mapping[str, Any]) -> bool:
    """結末記録の候補の組の欄が空（実行していない。D68 §3.3）か。欄そのものが無い記録には当て
    ない。"""
    search = outcome.get("search")
    variants = search.get("variants") if isinstance(search, Mapping) else None
    if not isinstance(variants, Mapping) or Variant.CANDIDATE.value not in variants:
        return False
    return variants[Variant.CANDIDATE.value] is None


def _file_sha256(path: Path) -> str | None:
    """診断のファイルのバイト列の SHA-256。読めなければ `None`（無い・権限が無い・ディレクトリ）。

    読めないときはキャッシュを使わずに評価の読み口へ進め、その組だけを「読めない」にする
    （D48 §7.1 の組ごとの決まり。もう片方の組の材料は返す）。
    """
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _read_variant(
    directory: Path,
    variant: Variant,
    recorded: str | None,
    cache: DiagnosticsCache,
) -> VariantDiagnostics:
    """組 1 つを読む（結末記録はあるときだけ呼ぶ）。照合の順はレポートの書き手と同じ。"""
    path = search_directory(directory) / trade_diagnostics_name(variant)
    if not (path.exists() or path.is_symlink()):
        if recorded is None:
            return VariantDiagnostics(variant, DiagnosticsState.BEFORE)
        return VariantDiagnostics(variant, DiagnosticsState.UNREADABLE, reason=REASON_FILE_MISSING)
    before = None if path.is_symlink() else _file_sha256(path)
    key = _cache_key(directory, variant, recorded, before)
    if before is not None:
        cached = cache.lookup(key, variant)
        if cached is not None:
            return cached
    try:
        report = read_trade_diagnostics(directory, variant)
    except KernelValueError as exc:
        reason = _REASON_READ.format(detail=_scrub(str(exc), directory))
        return VariantDiagnostics(variant, DiagnosticsState.UNREADABLE, reason=reason)
    if report is None:  # 読む間に消えた
        if recorded is None:
            return VariantDiagnostics(variant, DiagnosticsState.BEFORE)
        return VariantDiagnostics(variant, DiagnosticsState.UNREADABLE, reason=REASON_FILE_MISSING)
    if recorded is None:
        return VariantDiagnostics(variant, DiagnosticsState.UNREADABLE, reason=REASON_NO_DIGEST)
    if trade_diagnostics_digest(report).hex != recorded:
        return VariantDiagnostics(variant, DiagnosticsState.UNREADABLE, reason=REASON_MISMATCH)
    found = _from_report(variant, report)
    # 記録と合った材料だけをキャッシュに入れる。読む間にファイルが替わったら入れない（次の作り
    # 直しで読み直す）。
    if before is not None and _file_sha256(path) == before:
        cache.store(key, found)
    return found


def read_version_diagnostics(
    directory: Path,
    outcome: Mapping[str, Any] | None,
    cache: DiagnosticsCache | None = None,
) -> VersionDiagnostics:
    """版 1 つの診断の表示の材料を、組ごとに作る（D48 §7.1・§8.1）。

    `directory` は版のディレクトリ、`outcome` はその版の結末記録（`experiment_outcome.json` を
    JSON として読んだ中身。無ければ `None`）。タブを押せるか（レポートがあるか）は呼ぶ側が決める。
    結末記録が無い版は、診断のファイルを読まずに「途中で止まった」にする（記録の無い成果物は信じ
    ない。D44 §6.2）。
    """
    used = cache or DiagnosticsCache(None)
    if outcome is None:
        return VersionDiagnostics(
            tuple(VariantDiagnostics(variant, DiagnosticsState.STOPPED) for variant in VARIANTS)
        )
    digests = _recorded_digests(outcome)

    def read(variant: Variant) -> VariantDiagnostics:
        if variant is Variant.CANDIDATE and candidate_not_run(outcome):
            return VariantDiagnostics(variant, DiagnosticsState.NOT_RUN)
        if digests is None:
            return VariantDiagnostics(
                variant, DiagnosticsState.UNREADABLE, reason=REASON_BAD_RECORD
            )
        return _read_variant(directory, variant, digests.get(variant.value), used)

    return VersionDiagnostics(tuple(read(variant) for variant in VARIANTS))
