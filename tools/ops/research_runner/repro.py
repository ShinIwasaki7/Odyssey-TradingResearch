"""元の実験の再現を、元の計算と同じコミットで実行するための部品（D56）。

Voyager Research Engine の本体（`runner.py`）が使う、状態を持たない部品だけを置く。

- **元のコミット**（D56 §4.1、D65 §5.2）: 版 1 の計算の結末の記録（`experiment_outcome.json`）から、
  コミット・未コミットの変更の印・プログラムと依存の要約値だけを読む（`read_origin`）。
  再現のコマンドがいまのプログラムと比べる相手と同じ記録である。記録票（`experiment_manifest.json`）
  は、実行し直しても最初の起動の物が残るので使わない。
- **終わり方の読み方**（D56 §5.7 の表が正本）: 終了コードと、再現の報告 `reproduction.json` の
  `verdict` の 1 項目だけから決める（`parse_verdict`・`classify_end`）。照合の行は読まない。
- **出力のフォルダ**（D56 §6.2）: 前の報告か計算の写しが残る `v1/` には書かず、`redo-<n>/` に書く
  （`next_out`）。読むのはその起動で使ったフォルダの報告だけ（`latest_out`・`job_out`）。

成績の数値は扱わない。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Final

from tools.cloud.spread_transfer import TRANSFER_FILES
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.disk import REPRO_KEEP, REPRO_RUNS, redo_number

__all__ = [
    "ENVIRONMENT_VERDICT",
    "OLD_MISMATCH_DETAIL",
    "OUTCOME_FILE",
    "SEARCH_DIR",
    "MANIFEST_FILE",
    "REPRO_JOB_FLOOR",
    "WORKTREE_PREFIX",
    "EndKind",
    "Origin",
    "ReproEnd",
    "classify_end",
    "job_out",
    "latest_out",
    "next_out",
    "parse_verdict",
    "read_origin",
    "snapshot_missing",
    "spread_table_missing",
    "swap_table_missing",
]

#: 版 1 の計算の記録票の名前（版のフォルダの直下。D07 §19.2）。やり直す前に、名前だけを見る。
MANIFEST_FILE: Final = "experiment_manifest.json"
#: 版 1 の計算の結末の記録の名前と、探索の記録のフォルダの名前（版のフォルダの直下。D56 §6.1）。
OUTCOME_FILE: Final = "experiment_outcome.json"
SEARCH_DIR: Final = "search"
#: 環境違いを不一致と分ける前（D56 の 1 本目の実装の前）の `REPRO_MISMATCH` の細部の文の形。分けた
#: 後の細部には、報告を読んだ結果か時間の上限が続くので、当たらない。
OLD_MISMATCH_DETAIL: Final = re.compile(r"終了コード \d+")
#: 再現だけの worktree の名前の頭（`.claude/worktrees/runner-repro-<カード>`。D56 §4.2、仮置き 3）。
WORKTREE_PREFIX: Final = "runner-repro-"
#: AWS の再現の仕事が版のフォルダを書き戻さなくなった変更（PR #405、2026-12-14）のコミット。これを
#: 含まない元のコミットでは、計算機を起こさない（D56 §4.4、仮置き 12）。
REPRO_JOB_FLOOR: Final = "5ce7e61bd71da06354ad1db81ffae21bf00f0c0e"
#: 再現のコマンドの「一致でない」終了コード（D07 §21。環境違いにも結果の不一致にも使う）。
EXIT_NOT_REPRODUCED: Final = 6

#: 再現の判定のうち、環境違い（D07 §21.2 の 5 値の 1 つ）。
ENVIRONMENT_VERDICT: Final = "ENVIRONMENT_MISMATCH"
#: 一致以外の判定 → issue に書く言葉。
_VERDICT_WORDS: Final = {
    ENVIRONMENT_VERDICT: "元の計算とプログラム・依存・環境のどれかが違う（計算はしていない）",
    "RESULT_MISMATCH": "計算し直した結果が元の計算と違う",
    "MANIFEST_TAMPERED": "元の計算の記録が書き換わっている",
    "RUN_ID_MISMATCH": "記録から組み立て直した実行の識別子が元の計算と違う",
}

_COMMIT: Final = re.compile(r"[0-9a-f]{40}")
_DIGEST: Final = re.compile(r"[0-9a-f]{64}")
#: 計算機の中の出力のルートディレクトリの置き換えの印（仕事の書式の引数。
#: `tools/cloud/compute_agent`）。
_OUT_MARK: Final = "{out}/"


# --- 元の計算の結末の記録（D56 §4.1、D65 §5.2） ---------------------------------------------


@dataclass(frozen=True, slots=True)
class Origin:
    """元の計算の結末の記録のうち、再現の起動の前に使う項目。"""

    commit: str | None
    dirty: bool
    code_digest: str
    lock_digest: str

    @property
    def commit_ok(self) -> bool:
        return self.commit is not None and _COMMIT.fullmatch(self.commit) is not None


def read_origin(raw: bytes | None) -> Origin:
    """結末の記録の中身から元のコミットなどを読む。無い・読めなければ `ToolFailure`。"""
    if raw is None:
        raise ToolFailure(f"元の計算の結末の記録（{OUTCOME_FILE}）が無い")
    try:
        data: Any = json.loads(raw)
    except ValueError as exc:
        raise ToolFailure(f"元の計算の結末の記録（{OUTCOME_FILE}）を読めない") from exc
    if not isinstance(data, dict):
        raise ToolFailure(f"元の計算の結末の記録（{OUTCOME_FILE}）が対応表でない")
    commit, dirty = data.get("git_commit"), data.get("git_dirty")
    code, lock = data.get("code_digest"), data.get("lock_digest")
    if (
        not (commit is None or isinstance(commit, str))
        or not isinstance(dirty, bool)
        or not (isinstance(code, str) and _DIGEST.fullmatch(code))
        or not (isinstance(lock, str) and _DIGEST.fullmatch(lock))
    ):
        raise ToolFailure(f"元の計算の結末の記録（{OUTCOME_FILE}）の項目の形が違う")
    return Origin(commit, dirty, code, lock)


# --- やり直す前に確かめる入力（D56 §6.1。名前だけを見る） -----------------------------------


def snapshot_missing(names: Iterable[str]) -> bool:
    """研究の保存先の snapshot（`names` は snapshot のフォルダからの相対の名前）が足りないか。
    `manifest.json` と、研究期間の区分の物が 1 つ以上あればよい。"""
    from odyssey_fx.marketdata.domain.access import AccessClass

    part = f"/{AccessClass.RESEARCH_HISTORY.value}/"
    found = list(names)
    return "manifest.json" not in found or not any(part in f"/{name}" for name in found)


def swap_table_missing(names: Iterable[str]) -> bool:
    """研究の保存先のスワップの値の版（`names` は版のフォルダからの相対の名前）が足りないか。"""
    return not {"manifest.json", "table.csv"} <= set(names)


def spread_table_missing(names: Iterable[str]) -> bool:
    """研究の保存先の幅の表の版（`names` は版のフォルダからの相対の名前）が足りないか。"""
    return not TRANSFER_FILES <= set(names)


# --- 終わり方の読み方（D56 §5.7） -----------------------------------------------------------


class EndKind(Enum):
    """再現の終わり方（ロックの拒否と置き先の食い違いは、この前に分ける）。"""

    #: 一致（行 1）。
    MATCH = "match"
    #: 環境違い（行 3 と、行 8a・9・11 の環境違い）。
    ENVIRONMENT = "environment"
    #: 不一致（行 4〜7 と、行 8a・9・11 のほかの判定）。
    MISMATCH = "mismatch"
    #: 採れる結果が無い（行 8b・10・11）。
    NO_RESULT = "no_result"


@dataclass(frozen=True, slots=True)
class ReproEnd:
    kind: EndKind
    #: 止まりの細部と issue に書く文（終わり方・判定の名前・報告の場所。成績は書かない）。
    detail: str


def parse_verdict(raw: bytes | None) -> str | None:
    """報告の `verdict`。読めない・知らない値・「一致」は `None`（一致は終了コード 0 で初めて
    数える。D56 §0.3）。"""
    if raw is None:
        return None
    try:
        data: Any = json.loads(raw)
    except ValueError:
        return None
    value = data.get("verdict") if isinstance(data, dict) else None
    return value if isinstance(value, str) and value in _VERDICT_WORDS else None


def classify_end(code: int | None, verdict: str | None, *, how: str, report: str) -> ReproEnd:
    """終了コード（無ければ `None`）と `parse_verdict` の値から終わり方を決める。`how` は終わり方の
    文（「終了コード 6」など）、`report` は報告の場所。"""
    if code == 0:
        return ReproEnd(EndKind.MATCH, how)
    if verdict is not None:
        kind = EndKind.ENVIRONMENT if verdict == ENVIRONMENT_VERDICT else EndKind.MISMATCH
        return ReproEnd(
            kind, f"{how}。判定は {verdict}（{_VERDICT_WORDS[verdict]}）。報告の場所: {report}"
        )
    unread = f"{how}。判定の記録を読めない（報告が無い・壊れている・「一致」と書いてある）"
    if code == EXIT_NOT_REPRODUCED:
        return ReproEnd(EndKind.MISMATCH, f"{unread}。報告の場所: {report}")
    return ReproEnd(EndKind.NO_RESULT, unread)


# --- 出力のフォルダ（D56 §6.2） -------------------------------------------------------------


def _used(names: Iterable[str]) -> dict[int, bool]:
    """`v1/` からの相対の名前 → フォルダの番号（0 は `v1/`）ごとに、報告か計算の写しがあるか。"""
    found: dict[int, bool] = {}
    for name in names:
        head, _, rest = name.partition("/")
        number = redo_number(head)
        inner = (rest if number is not None else name).partition("/")[0]
        key = number or 0
        found[key] = found.get(key, False) or inner in {REPRO_KEEP, REPRO_RUNS}
    return found


def _out_name(number: int) -> str:
    return "" if number == 0 else f"redo-{number}"


def next_out(names: Iterable[str]) -> str:
    """これから起動する再現の出力のフォルダ（`v1/` からの相対の名前。`v1/` そのものは空文字）。

    番号が一番大きいフォルダに報告も `runs/` も無ければそれを使い、あれば次の番号。`redo-<n>/` が
    あるときは `v1/` に戻らない（終わった後に読むのは番号が一番大きいフォルダなので、`v1/` に
    書くと前の回の報告を読み違える）。
    """
    used = _used(names)
    last = max(used, default=0)
    return _out_name(last + 1 if used.get(last, False) else last)


def latest_out(names: Iterable[str]) -> str:
    """Mac の再現が使ったフォルダ（番号が一番大きいもの。無ければ `v1/`）。"""
    return _out_name(max(_used(names), default=0))


def job_out(argv: Sequence[str]) -> str | None:
    """AWS の再現の仕事の引数の `--out` から、研究の保存先の中の出力のフォルダの名前。"""
    parts = list(argv)
    if "--out" not in parts[:-1]:
        return None
    value = parts[parts.index("--out") + 1]
    return value.removeprefix(_OUT_MARK) if value.startswith(_OUT_MARK) else None
