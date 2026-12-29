"""検査 1: 3 つの台帳の読込の検査と、台帳と封印の記録が追記だけであること（D25 §6.3 の 1）。

- 試行台帳 `research/trial_ledger.jsonl`: 読込の検査 L0〜L10（D09 §10.12.2）。成果物を読む L11 は
  CI で読めない `runs/` を読むので当てない（Voyager Research Engine がコミットの前に当てる。D25 の
  仮置き 20）。
- 審査台帳 `research/adoption_reviews.jsonl`: 同じ形の読込の検査（D16 §10.2）。
- 最終検証の台帳 `research/final_validations.jsonl`: 行の形・正規化・鎖（D09 §9.10.5）。

読むのは `src/odyssey_fx` の読込の関数だけで、検査の規則をここに書き直さない（D01）。
末尾の書きかけ（改行で終わらない断片）は、読込では失敗にしないが、版管理に入れると次の追記が
切り詰めて「追記だけ」が崩れるので、CI では落とす（本 PR の仮置き）。

追記だけの検査（基点の中身が、先頭の中身の始まりとバイト単位で同じ）は、封印したデータの記録にも
当てる（D25 §6.3 の【2026-12-27 注記】）。

- 消費の記録 `data/snapshots/*/access_log.jsonl`（ADR-0014）: 封印を解いて使った記録。
- 品質確認の閲覧の記録 `research/quality_access_log.jsonl`（ADR-0035 第4項）。

こちらは、基点にあるファイルが残っていることも確かめる。新しいファイルは許す。行の形は読まない。
末尾の書きかけは、上と同じ理由で落とす（基点から変わった記録と、新しい記録だけを見る）。

出力には食い違いの種類とパスと行番号だけを書く（行の中身・判定の値を書かない）。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Final

from odyssey_fx.app.final_validation_records import FinalLedgerError, parse_final_ledger
from odyssey_fx.app.holdout_access_log import ACCESS_LOG_FILE
from odyssey_fx.evaluation.adapters.fs_store import parse_trial_ledger_bytes
from odyssey_fx.evaluation.adapters.review_store import (
    ReviewLedgerReadFailure,
    parse_review_ledger_bytes,
)
from odyssey_fx.evaluation.application.ports import TrialLedgerReadFailure
from odyssey_fx.marketdata.adapters.quality_access_log_store import QUALITY_ACCESS_LOG_PATH
from tools.ops.runner_ci.model import CheckInput, CheckResult, Snapshot, result

NAME: Final = "台帳（3 つの台帳の読込の検査と、台帳と封印の記録が追記だけであること）"
_TORN_TAIL: Final = "TORN_TAIL（末尾に改行で終わらない断片）"


def _line(number: int | None) -> str:
    return "" if number is None else f"（行 {number}）"


def _trial(data: bytes) -> str | None:
    read = parse_trial_ledger_bytes(data)
    if isinstance(read, TrialLedgerReadFailure):
        return f"{read.kind.value}{_line(read.line_number)}"
    return _TORN_TAIL if read.torn_tail else None


def _review(data: bytes) -> str | None:
    read = parse_review_ledger_bytes(data)
    if isinstance(read, ReviewLedgerReadFailure):
        return f"{read.kind.value}{_line(read.line_number)}"
    return _TORN_TAIL if read.torn_tail else None


def _final(data: bytes) -> str | None:
    try:
        parse_final_ledger(data)
    except FinalLedgerError as exc:
        # 理由の文は値を含みうるので書かない（形・正規化・鎖・書きかけのどれか）。
        return f"FINAL_LEDGER_INVALID{_line(exc.line)}"
    return None


#: （人が読む名前, リポジトリのルートディレクトリからのパス, 読込の検査）。
LEDGERS: Final[tuple[tuple[str, str, Callable[[bytes], str | None]], ...]] = (
    ("試行台帳", "research/trial_ledger.jsonl", _trial),
    ("審査台帳", "research/adoption_reviews.jsonl", _review),
    ("最終検証の台帳", "research/final_validations.jsonl", _final),
)

#: 消費の記録の保存先（snapshot ごとに 1 つ）と、パスの形。
_SNAPSHOTS: Final = "data/snapshots/"
_CONSUMPTION_LOG: Final = re.compile(rf"{_SNAPSHOTS}[^/]+/{re.escape(ACCESS_LOG_FILE)}")


def _first_difference_line(base: bytes, head: bytes) -> int:
    """基点と先頭が最初に違うバイトのある行の番号（1 始まり）。"""
    limit = min(len(base), len(head))
    index = next((i for i in range(limit) if base[i] != head[i]), limit)
    return base.count(b"\n", 0, index) + 1


def _sealed_logs(snapshot: Snapshot) -> dict[str, str]:
    """その時点にある封印の記録（パス → 人が読む名前）。"""
    logs = {
        path: "消費の記録" for path in snapshot.list(_SNAPSHOTS) if _CONSUMPTION_LOG.fullmatch(path)
    }
    viewed = QUALITY_ACCESS_LOG_PATH.as_posix()
    if viewed in snapshot.list(viewed):
        logs[viewed] = "品質確認の閲覧の記録"
    return logs


def _sealed_log_problems(base: Snapshot | None, head: Snapshot) -> list[str]:
    """基点にある封印の記録が残り、基点の中身で始まること。変わった記録の末尾が書きかけでないこと。

    末尾は、基点と違う記録（新しい記録を含む）だけを見る。関係の無い PR まで落とさないためである。
    """
    recorded = {} if base is None else _sealed_logs(base)
    problems: list[str] = []
    for path, label in (recorded | _sealed_logs(head)).items():
        before = None if base is None else base.read(path)
        data = head.read(path)
        if data is None or (before is None and path in recorded):
            problems.append(f"{label} {path}: 記録が消えているか、読めない（消してはならない）")
            continue
        if before is not None and not data.startswith(before):
            problems.append(
                f"{label} {path}: 基点の記録がこの版の記録の先頭と一致しない"
                f"（行 {_first_difference_line(before, data)} から違う。追記だけでない）"
            )
        if data != before and data and not data.endswith(b"\n"):
            problems.append(f"{label} {path}: {_TORN_TAIL}")
    return problems


def check_ledgers(given: CheckInput) -> CheckResult:
    problems: list[str] = []
    notes: list[str] = []
    for label, path, parse in LEDGERS:
        data = given.head.read(path)
        if data is None:
            problems.append(f"{label} {path}: FILE_MISSING（版管理に無い。D09 §10.12.2 の L0）")
            continue
        defect = parse(data)
        if defect is not None:
            problems.append(f"{label} {path}: 読込の検査に当たった {defect}")
        if given.base is None:
            notes.append(f"{label}: 基点が無い push なので、追記だけの検査は当てない")
            continue
        before = given.base.read(path)
        if before is None:
            if data:
                problems.append(
                    f"{label} {path}: 基点に台帳が無いのに、空でない台帳を足している"
                    "（台帳は空のファイルとして置き、追記で伸ばす）"
                )
            continue
        if not data.startswith(before):
            problems.append(
                f"{label} {path}: 基点の台帳がこの版の台帳の先頭と一致しない"
                f"（行 {_first_difference_line(before, data)} から違う。追記だけでない）"
            )
    if given.base is None:
        notes.append("封印の記録: 基点が無い push なので、追記だけの検査は当てない")
    problems += _sealed_log_problems(given.base, given.head)
    notes.append(
        "試行台帳の成果物からの逆照合 L11 は CI では当てない（Voyager Research Engine が"
        "コミットの前に当てる）"
    )
    return result(1, NAME, problems, notes)
