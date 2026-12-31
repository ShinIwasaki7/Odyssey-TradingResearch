"""封印の閲覧の「判定待ちの記録」の検査（D25 §6.5 の 2026-12-28 の注記、D50 §5.5）。

Voyager Research Engine が最終検証を起動する直前に、記録のファイル（既定は
`~/odyssey_d50_seen/pending_judgments.md`）を 1 回読み、起動してよいかを返す。読むだけで、書かない・
作らない・直さない。

起動してよいのは、ファイルを読めて、空の行のほかの全部の行が決まった形で、状態がどれも「済み」の
ときだけ（行が 1 つも無いときを含む）。次のどれかなら起動させない:

- 止まる状態（「待ち」「違反と分かった（行はまだ）」）の行がある。
- ファイルが無い・ふつうのファイルでない・開けない・文字として読めない。
- 決まった形でない行がある（書きかけ・書き間違い・見出しも。「済み」と推し量らない）。

決まった形（1 件 1 行）::

    - <閲覧の識別子> | <出た時刻。YYYY-MM-DD HH:MM JST> | <状態>

返す文は人間への問い（GitHub の issue）に出るので、行の数・行の番号・失敗の種類だけを書き、行の
中身とファイルの保存先は書かない（記録に書いてはいけない値が誤って入っていても、外へ出さない）。
"""

from __future__ import annotations

import re
import stat
from pathlib import Path
from typing import Final

__all__ = ["DONE", "PENDING", "VIOLATION", "default_pending_file", "pending_problems"]

#: 止まる状態（D50 §5.5 の「疑いのとき」の 3 つの状態のうち 2 つ）。
PENDING: Final = "待ち"
VIOLATION: Final = "違反と分かった（行はまだ）"
#: 止まらない状態。
DONE: Final = "済み"

_PLACE: Final = ("odyssey_d50_seen", "pending_judgments.md")
_LINE: Final = re.compile(
    r"- [^\s|]+ \| [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} JST \| "
    rf"(?P<state>{re.escape(PENDING)}|{re.escape(VIOLATION)}|{re.escape(DONE)})"
)
#: 問いに番号を並べる行の数の上限（長い別のファイルを置いたときに問いが膨らまないように）。
_SHOWN_LINES: Final = 5


def default_pending_file() -> Path:
    """人間の Mac の記録の保存先（版管理の外。D50 §5.5）。"""
    return Path.home().joinpath(*_PLACE)


def pending_problems(path: Path | None) -> tuple[str, ...]:
    """最終検証を始めてはいけない理由の文（問いに 1 行ずつ出す）。空なら始めてよい。

    `path` が `None`（保存先が渡されていない）も、確かめられないので始めさせない。
    """
    if path is None:
        return ("判定待ちの記録: 保存先が Voyager Research Engine に渡されていない",)
    try:
        # 名前つきパイプなどを開いて 1 歩が固まらないよう、先に種類を見る。
        if not stat.S_ISREG(path.stat().st_mode):
            return ("判定待ちの記録: 読めない（ふつうのファイルでない）",)
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ("判定待ちの記録: ファイルが無い（行が無いときも、空のファイルを置く決まり）",)
    except (OSError, UnicodeDecodeError) as exc:
        return (f"判定待ちの記録: 読めない（{type(exc).__name__}）",)
    counts = {PENDING: 0, VIOLATION: 0, DONE: 0}
    malformed: list[int] = []
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        match = _LINE.fullmatch(line)
        if match is None:
            malformed.append(number)
        else:
            counts[match["state"]] += 1
    problems = [
        f"判定待ちの記録: 「{state}」の行が {counts[state]} 件ある"
        for state in (PENDING, VIOLATION)
        if counts[state]
    ]
    if malformed:
        shown = "・".join(str(number) for number in malformed[:_SHOWN_LINES])
        more = " ほか" if len(malformed) > _SHOWN_LINES else ""
        problems.append(
            f"判定待ちの記録: 決まった形でない行が {len(malformed)} 件ある（{shown} 行目{more}）"
        )
    return tuple(problems)
