"""最終検証が使う幅の表の後継の版の検査（D50 第6.3.1節の B6・B7・P15。実装 PR 8）。

同じ検査を、候補を固定する前（項目 9）と、最終検証の計画の段（封印を開く前）で使う（確認ページ
2 回目の答え 1 = A）:

1. 記録（`confirm_successor`）: 指し示しと後継の版の記録が main と同じ、承認済み、研究期間の部分が
   候補の物と同じ、ツールの版と必要な日数が今の物、読んだ 1 分足が main の記録と同じ。
2. 日数の合否（`confirm_days`）: 執行の通貨だけ。
3. 系列のファイルの有無とハッシュ（`marketdata` の `series_files_problem`）: 計画の段だけ。

固定の前には、版管理の記録だけを見て、封印から作ったファイルは開かない（ADR-0046 第2項の 3）。

止まったときに出すのは、理由・通貨ペア・区間の終わりの週だけ（1 回目の答え 2 = A）。幅の値・観測の日
数・あと何日足りないかは出さない。1 分足の照らしは 8 通貨で 1 つの値なので、どの通貨の違いでも止まる
（1 回目の答え 6 = A）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Final

from odyssey_fx.app.config.loader import ConfigError
from odyssey_fx.app.config.spread_sealed import (
    SEALED_REQUIRED_DAYS_PATH,
    load_sealed_required_days,
)
from odyssey_fx.app.config.spread_successor import SPREAD_SUCCESSOR_PATH, load_spread_successor
from odyssey_fx.app.final_validation import approved_manifests_at_origin
from odyssey_fx.app.holdout_access_log import GitHoldoutAccessLog
from odyssey_fx.app.spread_sealed import SPREAD_SEALED_TOOL
from odyssey_fx.evaluation.domain.final_validation import FinalReason, WindowRefusal
from odyssey_fx.evaluation.domain.quality_permit import SEALED_INTAKE_SYMBOLS
from odyssey_fx.marketdata.adapters.spread_final_store import (
    SpreadWeekKey,
    read_successor_record,
)
from odyssey_fx.marketdata.application.spread_sealed_intake import (
    MinutePartition,
    _source_digest,
    choose_weeks,
)
from odyssey_fx.marketdata.domain.access import OANDA_SEALED_CLASSES, SEALED_RESEARCH_UNTIL
from odyssey_fx.marketdata.domain.errors import SealedSpreadStop
from odyssey_fx.marketdata.domain.series import PriceBasis
from odyssey_fx.marketdata.domain.spread_sealed import IngestedSpreadPart
from odyssey_fx.marketdata.domain.spread_table import SpreadTableRef
from odyssey_fx.marketdata.domain.time_rule import TimeRuleVariant

__all__ = [
    "SPREAD_TABLES_DIRECTORY",
    "SpreadStop",
    "SpreadStopKind",
    "SpreadSuccessor",
    "confirm_days",
    "confirm_successor",
    "same_as_main",
    "spread_refusal",
]

#: 幅の表の版の保存先（リポジトリのルートディレクトリからの相対パス。D50 第6.1節）。
SPREAD_TABLES_DIRECTORY: Final = Path("data") / "spread_tables"

_MANIFEST: Final = "manifest.json"
_WEEK: Final = "%Y%m%dT%H%MZ"
#: 合否の始まり（封印の期間の最初の週）。
_FIRST_WEEK: Final = SEALED_RESEARCH_UNTIL.value.strftime(_WEEK)


class SpreadStopKind(Enum):
    """止まった理由の種類（値は画面に出す言葉）。"""

    RECORD = "承認の記録が使えない"
    RULES = "ツールの版か規則（必要な日数・カレンダー）が今の物と違う"
    SOURCE = "読んだ 1 分足が main の記録と違う"
    FILES = "系列のファイルが記録と合わない"
    OTHER_START = "合否の行が無い（区間の始まりが封印の期間の最初の週と違う）"
    NOT_REACHED = "取り込みが届いていない"
    INSUFFICIENT = "日数が足りない"


#: 記録の不備（作り直しと切り替えの後に確かめ直す）。
_DEFECTS: Final = frozenset({SpreadStopKind.RECORD, SpreadStopKind.RULES, SpreadStopKind.SOURCE})
_NEXT_STEP: Final = {
    SpreadStopKind.OTHER_START: (
        "始まりが違う区間の合否の出し方は、まだ決めていない（D50 第0.3節の「最終検証の読む口の後に"
        "残る点」）"
    ),
    SpreadStopKind.NOT_REACHED: "取り込みの go と、使う版の切り替えの merge の後にやり直せる",
    SpreadStopKind.FILES: "同じ中身のファイルに戻してから、やり直せる",
}


@dataclass(frozen=True, slots=True)
class SpreadStop:
    """使えない理由。`detail` に値・件数を書かない。"""

    kind: SpreadStopKind
    detail: str

    @property
    def text(self) -> str:
        return f"理由: {self.kind.value}。{self.detail}"

    @property
    def next_step(self) -> str | None:
        """次に何をすれば進めるか（日数の不足には無い）。"""
        if self.kind in _DEFECTS:
            return "作り直しと切り替えの後に、「確かめをやり直す」を選ぶ"
        return _NEXT_STEP.get(self.kind)


@dataclass(frozen=True, slots=True)
class SpreadSuccessor:
    """確かめた後継の版（参照と、封印の部分の記録）。"""

    ref: SpreadTableRef
    part: IngestedSpreadPart


def same_as_main(log: GitHoldoutAccessLog, relative: Path, local: Path) -> bool:
    """手元の `local` が、main（origin の既定ブランチ）の `relative` と 1 字も違わないか。"""
    try:
        data = local.read_bytes()
    except OSError:
        return False
    return data == log.read_at_origin(relative.as_posix())


def confirm_successor(
    repo_root: Path, tables_root: Path, log: GitHoldoutAccessLog, record_ref: SpreadTableRef
) -> SpreadSuccessor | SpreadStop:
    """指し示しが指す後継の版を、版管理の記録だけで確かめる（封印から作ったファイルを開かない）。

    `record_ref` は候補の記録票の表の版の参照。研究期間の部分のダイジェストだけを照らし、版の識別子
    は照らさない（2 回目の答え 3 = A: 値が同じなら元の表の版は違ってよい）。
    """
    root = Path(repo_root)
    try:
        version = load_spread_successor(root / SPREAD_SUCCESSOR_PATH)
    except ConfigError as error:
        return SpreadStop(SpreadStopKind.RECORD, f"指し示しのファイルが読めない: {error}")
    if not same_as_main(log, SPREAD_SUCCESSOR_PATH, root / SPREAD_SUCCESSOR_PATH):
        return SpreadStop(SpreadStopKind.RECORD, "指し示しのファイルが main と違う")
    if not same_as_main(
        log,
        SPREAD_TABLES_DIRECTORY / version / _MANIFEST,
        Path(tables_root) / version / _MANIFEST,
    ):
        return SpreadStop(SpreadStopKind.RECORD, f"後継の版 {version} の記録が main と違う")
    ref = SpreadTableRef(version_id=version, research_part_digest=record_ref.research_part_digest)
    try:
        part = read_successor_record(tables_root, ref)
    except SealedSpreadStop as stopped:
        return SpreadStop(SpreadStopKind.RECORD, str(stopped))
    if (part.tool, part.tool_version) != (SPREAD_SEALED_TOOL.name, SPREAD_SEALED_TOOL.version):
        return SpreadStop(SpreadStopKind.RULES, f"後継の版 {version} を作ったツールの版が古い")
    try:
        required = load_sealed_required_days(root / SEALED_REQUIRED_DAYS_PATH)
    except ConfigError as error:
        return SpreadStop(SpreadStopKind.RULES, f"必要な日数の設定が読めない: {error}")
    if part.required != required:
        return SpreadStop(SpreadStopKind.RULES, f"後継の版 {version} の必要な日数が今の設定と違う")
    if _main_source_digest(log, part) != part.source_digest:
        return SpreadStop(
            SpreadStopKind.SOURCE,
            f"後継の版 {version} が読んだ 1 分足をまとめた値が、main の記録から計算した値と違う",
        )
    return SpreadSuccessor(ref=ref, part=part)


def _main_source_digest(log: GitHoldoutAccessLog, part: IngestedSpreadPart) -> str | None:
    """main の承認済みの記録に取り込みと同じ選び方を当て、1 分足のハッシュをまとめた値を作る。

    比べるのは、取り込んだ最後の週まで。main の記録が読めない・週に抜けがある・同じ週の中身が 2 通り
    あるときは `None`（どれも「違う」に倒す）。
    """
    manifests = approved_manifests_at_origin(log)
    if isinstance(manifests, WindowRefusal):
        return None
    last = max(item.week_start for item in part.files)
    found: list[MinutePartition] = []
    for snapshot_id, manifest in sorted(manifests.items()):
        mt5 = manifest.conversion.mt5
        if (
            mt5 is None
            or manifest.approval is None
            or mt5.time_rule_table.variant is not TimeRuleVariant.STANDARD
        ):
            continue
        found.extend(
            MinutePartition(
                snapshot_id=snapshot_id,
                approved_at=manifest.approval.approved_at,
                partition_id=record.partition_id,
                digest=record.digest.hex,
            )
            for record in manifest.partitions
            if record.access_class in OANDA_SEALED_CLASSES
            and record.partition_id.series.timeframe.id == "1m"
            and record.partition_id.series.basis is PriceBasis.BID
        )
    try:
        return _source_digest(
            choose_weeks(
                (item for item in found if item.period.start.value.strftime(_WEEK) <= last),
                sorted(str(symbol) for symbol in SEALED_INTAKE_SYMBOLS),
            )
        )
    except SealedSpreadStop:
        return None


def confirm_days(
    part: IngestedSpreadPart, symbol: str, weeks: tuple[SpreadWeekKey, ...]
) -> SpreadStop | None:
    """執行の通貨 `symbol` の、区間 `weeks`（週の順）の日数の合否を見る（足りれば `None`）。"""
    if not weeks:
        return SpreadStop(SpreadStopKind.RECORD, f"{symbol} を読む週が無い")
    last = weeks[-1][2]
    where = f"通貨ペア: {symbol}。区間の終わりの週: {last[:4]}-{last[4:6]}-{last[6:8]} に始まる週"
    if weeks[0][2] != _FIRST_WEEK:
        return SpreadStop(SpreadStopKind.OTHER_START, where)
    row = next(
        (item for item in part.sufficiency if (item.symbol, item.week_start) == (symbol, last)),
        None,
    )
    if row is None:
        return SpreadStop(SpreadStopKind.NOT_REACHED, where)
    return None if row.sufficient else SpreadStop(SpreadStopKind.INSUFFICIENT, where)


def spread_refusal(stop: SpreadStop) -> WindowRefusal:
    """計画の段の止まり（選べる物は「止めたまま」と「取り下げる」。1 回目の答え 3 = A）。"""
    return WindowRefusal(
        FinalReason.SPREAD_DAYS_INSUFFICIENT
        if stop.kind is SpreadStopKind.INSUFFICIENT
        else FinalReason.SPREAD_SEALED_PART_MISSING,
        f"{stop.kind.value}。{stop.detail}",
        screen=(
            "止めました。封印は開いていません。",
            stop.text,
            *(() if stop.next_step is None else (stop.next_step,)),
            "選べる物:",
            "1. 止めたままにする（止めたままの間は、審査の順で後の候補も待つ）",
            "2. 取り下げる（封印は使わず、次の候補が進める）",
        ),
    )
