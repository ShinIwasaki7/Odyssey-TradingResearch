"""「違反でない」と判定した閲覧を記録する管理コマンドの中身（ADR-0035 の追補 2026-12-27）。

人間だけが使う管理コマンド `odyssey-fx gate judge-no-violation`（`app.cli`）が呼ぶ。値が画面に出た
疑いなどで止まった封印の閲覧を、人間が「違反でない」と判定したとき、品質確認の閲覧の記録
`research/quality_access_log.jsonl` に「違反でない」の行を 1 行足す。

- **手元に足すだけ**: commit も push もしない。main へは、閲覧の記録だけの PR で入れる。
- **封印の状態を変えない**: 消費の記録に触れず、違反の範囲にも入らない。この行を読んで動きを変える
  プログラムは無い（取り込みと承認は、手順で止める）。
- **書ける閲覧**: 封印の閲覧だけ。研究期間の原ファイルの確かめは断る（違反の側のコマンドと同じ）。
  人間がまだ決めていない場合は、すべて断る（`_undecided`）。
- **1 つの閲覧に 1 行まで**。違反の行がある閲覧には足せない（逆の順は足せる）。
- **読むのは閲覧の記録だけ**。封印のデータも画面の控えも開かない。断る理由は決まった文と種類の名前
  だけで、記録の中身も例外の文も運ばない。
"""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from pathlib import Path

from odyssey_fx.app._clock import new_id as _new_id
from odyssey_fx.app.swap_sealed import SWAP_SEALED_TOOL
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.adapters.quality_access_log_store import (
    QUALITY_ACCESS_LOCK_PATH,
    QUALITY_ACCESS_LOG_PATH,
    QualityAccessLogFile,
)
from odyssey_fx.marketdata.domain.access import OANDA_SEALED_CLASSES
from odyssey_fx.marketdata.domain.quality_access import (
    RESEARCH_QUALITY_CLASSES,
    QualityAccessEnd,
    QualityAccessJudgment,
    QualityAccessLogFailure,
    QualityAccessNoViolation,
    QualityAccessResult,
    QualityAccessStart,
    QualityCheckKind,
    QualityLogAppendRefusal,
    QualityLogAppendRefused,
    QualityRecordKind,
)

__all__ = ["NoViolationReason", "NoViolationRefused", "judge_no_violation"]


class NoViolationReason(Enum):
    """行を足さなかった理由（値は画面に出す決まった文）。"""

    INPUT = "引数の形が合わない（日時は 2026-10-29T12:00:00Z の形。名前は空にしない）"
    OUTSIDE = "閲覧の記録が、指定した作業フォルダの外を指している"
    LOG = "閲覧の記録が読めないか、行の並びに誤りがある（何も書いていない）"
    NO_START = "その識別子の「開始」の行が、閲覧の記録に無い"
    RESEARCH_HISTORY = "研究期間の原ファイルの確かめの閲覧には書けない（封印の閲覧だけ）"
    UNDECIDED = "この種類の閲覧に書けるかを、人間がまだ決めていない（何も書いていない）"
    JUDGED = "その閲覧には違反の行がある。打ち消すことはできない"
    REPEATED = "その閲覧には「違反でない」の行が既にある（1 つの閲覧に 1 行まで）"
    LOCKED = "閲覧の記録のロックがある。ほかの追記が動いているか、止まった追記が残した"
    APPEND = "追記か、書いた後の読み直しに失敗した。閲覧の記録の差分を人間が確かめる"


class NoViolationRefused(Exception):
    """行を足さなかったこと。`code` は記録の側の理由の種類の名前（無ければ `None`）。"""

    def __init__(self, reason: NoViolationReason, code: str | None = None) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.code = code


def _undecided(start: QualityAccessStart, end: QualityAccessEnd | None) -> str | None:
    """人間が「書ける」とまだ決めていない封印の閲覧なら、その場合の名前（決まっていれば `None`）。

    この PR の仮置き 2。一番きつい側（書かない）に置いた。答えが出たら、ここの枝だけを直す。
    """
    if start.record_kind is not QualityRecordKind.LIVE:
        return "RETROACTIVE"  # 後から記録した監査の閲覧
    if (
        start.check_kind is not QualityCheckKind.ACCEPTANCE
        or not start.classes <= OANDA_SEALED_CLASSES
    ):
        return "OTHER_ACCESS"  # 封印の取り込みのほかの閲覧
    if start.tool.name == SWAP_SEALED_TOOL.name:
        return "SWAP"  # スワップの封印の取り込みの閲覧
    if end is None:
        return "NO_END"  # 終了の行が無い（強制終了など）
    if end.result is not QualityAccessResult.COMPLETED:
        return "STOPPED"  # 途中で停止
    return None


def _refuse_outside(root: Path) -> None:
    """記録とロックの実体が作業フォルダの中にあるか（リンクで外へ書かない）。"""
    base = root.resolve()
    for relative in (QUALITY_ACCESS_LOG_PATH, QUALITY_ACCESS_LOCK_PATH):
        if (root / relative).resolve() != base / relative:
            raise NoViolationRefused(NoViolationReason.OUTSIDE)


def judge_no_violation(
    *,
    repo_root: Path,
    access_id: str,
    judged_by: str,
    judged_at: str,
    dry_run: bool = False,
    new_id: Callable[[], str] = _new_id,
) -> QualityAccessNoViolation:
    """確かめてから「違反でない」の行を 1 行足し、その行を返す（`dry_run` は確かめだけ）。"""
    root = Path(repo_root)
    try:
        if not judged_by.isprintable():
            raise ValueError("judged_by")
        row = QualityAccessNoViolation(
            row_id=new_id(),
            access_id=access_id,
            judged_at=UtcTime.parse(judged_at),
            judged_by=judged_by,
        )
    except ValueError:  # 例外の文は引数を写すので運ばない
        raise NoViolationRefused(NoViolationReason.INPUT) from None
    _refuse_outside(root)
    log = QualityAccessLogFile(root)
    contents = log.read()
    if isinstance(contents, QualityAccessLogFailure):
        raise NoViolationRefused(NoViolationReason.LOG, contents.kind.value)
    rows = [item for item in contents.rows if item.access_id == access_id]
    start = next((item for item in rows if isinstance(item, QualityAccessStart)), None)
    if start is None:
        raise NoViolationRefused(NoViolationReason.NO_START)
    if start.classes == RESEARCH_QUALITY_CLASSES:
        raise NoViolationRefused(NoViolationReason.RESEARCH_HISTORY)
    if any(isinstance(item, QualityAccessJudgment) for item in rows):
        raise NoViolationRefused(NoViolationReason.JUDGED)
    if any(isinstance(item, QualityAccessNoViolation) for item in rows):
        raise NoViolationRefused(NoViolationReason.REPEATED)
    end = next((item for item in rows if isinstance(item, QualityAccessEnd)), None)
    undecided = _undecided(start, end)
    if undecided is not None:
        raise NoViolationRefused(NoViolationReason.UNDECIDED, undecided)
    if dry_run:
        return row
    appended = log.append(row)
    if isinstance(appended, QualityLogAppendRefused):
        locked = appended.kind is QualityLogAppendRefusal.LOCKED
        raise NoViolationRefused(
            NoViolationReason.LOCKED if locked else NoViolationReason.APPEND, appended.kind.value
        )
    return row
