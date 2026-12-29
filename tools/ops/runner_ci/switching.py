"""検査 9: 最終検証が使う後継の版を切り替えてよいか（D50 第6.3.1節・D29 §3.9.7。D50 の実装 PR 8）。

指し示しのファイル（幅の表 `configs/spread/sealed_successor.yaml`、スワップ
`configs/swap/sealed_successor.yaml`）を変える PR でだけ動く。封印を使用済みにして結果がまだ無い候補
があれば落とす: その候補のやり直しは、run の識別子（後継の版が入る）が前と同じことを求めるので、途中
で切り替えると必ず断られ、使った封印が結果なしで終わる。

見るのは**基点（main）にある**消費の記録と最終検証の台帳だけ。その許可の台帳の行が main に入るまで数
える（やり直しの上限に達した候補も、失敗として閉じて行が入るまで。同じ PR に入れた行は数えない）。

出力は「該当あり」「該当なし」「読めない」だけで、候補・許可・件数・判定を書かない。
"""

from __future__ import annotations

from typing import Final

from odyssey_fx.app.config.spread_successor import SPREAD_SUCCESSOR_PATH
from odyssey_fx.app.config.swap_successor import SEALED_SUCCESSOR_PATH
from odyssey_fx.app.final_validation_records import (
    FINAL_LEDGER_PATH,
    FinalLedgerError,
    parse_final_ledger,
)
from odyssey_fx.app.holdout_access_log import ACCESS_LOG_FILE, MANIFEST_FILE
from odyssey_fx.app.sealed_intake import parse_consumption_bytes
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.adapters.parquet_store import manifest_from_bytes
from odyssey_fx.marketdata.domain.consumption_log import AccessLogReadFailure, ConsumptionReason
from tools.ops.runner_ci.model import CheckInput, CheckResult, Snapshot, Status, result

__all__ = ["POINTERS", "check_switching", "unfinished_permits"]

NAME: Final = "後継の版の切り替えの時期"
#: 切り替えのファイル（この検査が動く条件）。
POINTERS: Final = frozenset({SPREAD_SUCCESSOR_PATH.as_posix(), SEALED_SUCCESSOR_PATH.as_posix()})
_SNAPSHOTS: Final = "data/snapshots/"


def unfinished_permits(main: Snapshot) -> frozenset[str] | None:
    """封印を使用済みにして、台帳の行がまだ無い最終検証の許可（読めない記録があれば `None`）。"""
    ledger = main.read(FINAL_LEDGER_PATH.as_posix())
    if ledger is None:
        return None
    try:
        closed = {row.permit_id for row in parse_final_ledger(ledger).rows}
        used: set[str] = set()
        for path in main.list(_SNAPSHOTS):
            folder, _, name = path.rpartition("/")
            if name != ACCESS_LOG_FILE or folder.count("/") != 2:
                continue
            log, manifest = main.read(path), main.read(f"{folder}/{MANIFEST_FILE}")
            if not log:
                continue
            if manifest is None:
                return None
            parsed = parse_consumption_bytes(log, manifest_from_bytes(manifest, path))
            if isinstance(parsed, AccessLogReadFailure):
                return None
            used.update(
                row.permit_id
                for row in parsed.rows
                if row.reason is ConsumptionReason.FINAL_EVALUATION
            )
    except (FinalLedgerError, KernelValueError, ValueError, KeyError, TypeError):
        return None
    return frozenset(used - closed)


def check_switching(given: CheckInput) -> CheckResult:
    if not any(change.path in POINTERS for change in given.changes):
        return CheckResult(9, NAME, Status.NOT_APPLICABLE, ("切り替えのファイルを変えていない",))
    unfinished = None if given.base is None else unfinished_permits(given.base)
    if unfinished is None:
        return result(9, NAME, ["消費の記録か最終検証の台帳が読めない。確かめられないので止める"])
    if unfinished:
        return result(
            9,
            NAME,
            [
                "該当あり: 封印を使用済みにして、結果がまだ無い候補がある。やり直して終えるか、"
                "失敗として閉じ、その台帳の行を main に入れれば進める"
            ],
        )
    return result(9, NAME, [], ["該当なし（merge の直前に、この検査を実行し直す）"])
