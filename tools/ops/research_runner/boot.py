"""起動の値の比べ方（「起動し直した」の注記。D25 §2.4 の【2026-12-02 注記】、全体の状態 G2）。

起動の値は `sysctl -n kern.boottime` の出力の文字列の全体（例の形:
`{ sec = <秒>, usec = <マイクロ秒> } <日時の文字列>`）で、全体の状態の `boot_id` にその形のまま
残す。比べるのは秒（`sec`）だけで、前回との差が `SAME_BOOT_TOLERANCE_SECONDS`（120 秒）以内なら
同じ起動とみなす（人間の決定「秒の差が小さければ同じ起動（推奨）」）。マイクロ秒と日時の文字列の
違いは見ない。

判定の結果は注記 1 行にだけ使う（カード・run の扱いは変えない）。そのため、値を読めないときも
例外を出さず、黙って「別の起動ではない」か、今までの文字列の比べ方に倒す（下の各関数の説明）。
"""

from __future__ import annotations

import re
from typing import Final

__all__ = ["SAME_BOOT_TOLERANCE_SECONDS", "boot_seconds", "is_new_boot"]

#: 前回と今回の起動の時刻の秒の差がこの値以内なら同じ起動とみなす（ちょうど 120 秒も同じ起動）。
SAME_BOOT_TOLERANCE_SECONDS: Final = 120

# `usec = ` の中の `sec` に当たらないよう、前に英数字・下線が無い `sec` だけを読む。
_SEC = re.compile(r"(?<![0-9A-Za-z_])sec\s*=\s*(\d+)")


def boot_seconds(value: str) -> int | None:
    """起動の値から秒を取り出す。形が違う・空のときは `None`（例外を出さない）。"""
    match = _SEC.search(value)
    return int(match.group(1)) if match else None


def is_new_boot(previous: str, current: str) -> bool:
    """前回の起動の値 `previous` と今回の値 `current` から、別の起動かを返す。

    - 前回が空（初めての 1 歩）か、今回が空（コマンドの失敗）なら比べない（`False`）。
    - 両方から秒を取り出せたら、差の絶対値が `SAME_BOOT_TOLERANCE_SECONDS` を超えたときだけ `True`。
    - どちらかから秒を取り出せないときは、今までどおり文字列の全体を比べる（違えば `True`）。
    """
    if not previous or not current:
        return False
    before = boot_seconds(previous)
    now = boot_seconds(current)
    if before is None or now is None:
        return previous != current
    return abs(now - before) > SAME_BOOT_TOLERANCE_SECONDS
