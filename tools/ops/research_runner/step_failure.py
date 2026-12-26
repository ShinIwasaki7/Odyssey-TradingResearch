"""1 歩が最後まで進まずに終わったときの知らせ（D25 §2.4 の 2026-12-26 の注記、決定 D46-U2）。

1 歩のいちばん外側（`cli.main` の `step`）だけが使う。書くのは、答えの要らない知らせの issue
「実行器の 1 歩が進まない」だけで、2 つの場合がある。

- **想定していない失敗**（`ToolFailure` 以外の例外）で落ちた: すぐに書く。手元のファイルを読まない・
  書かないので、ディスクがいっぱいで状態を保存できないときも書ける見込み（`gh` が動くことが前提）。
- **想定した失敗**（`ToolFailure`）で 1 歩が終わることが `STEP_FAILURE_LIMIT` 続いた: 始まりの
  時刻を手元の控え（`Paths.step_failing_path`）で数える。控えを書けない間は数えられない。1 歩が
  最後まで進むと控えを消す。時刻の差で数え、Mac が眠っていた時間も含む。

同じ題の issue が開いていれば増やさない（閉じるのは人間）。ほかの知らせの口
（`Runner._notice_once`）は手元に控えを書いてから issue を作るので使わない。題の控えを残さない
ので、次の 1 歩の `Runner._close_orphan_issues` がこの issue を閉じることは無い。
issue に書くのは時刻と例外の型の名前だけ（例外の文は、標準エラーのログにだけ残る）。
知らせを書けなくても、1 歩の終わり方は変えない。
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Protocol

from tools.ops.research_runner.state import format_time, parse_time, write_json
from tools.ops.research_runner.texts import (
    NOTICE_LABEL,
    STEP_FAILED_NOTICE_TITLE,
    step_failed_body,
)

__all__ = ["STEP_FAILURE_LIMIT", "NoticeIssues", "StepFailures"]

#: 想定した失敗で 1 歩が終わることが続いたとき、知らせを書くまでの長さ（決定 D46-U2・D46-U5）。
STEP_FAILURE_LIMIT: Final = timedelta(hours=1)


class NoticeIssues(Protocol):
    """知らせに使う GitHub の操作（`ports.GitHub` の一部）。"""

    def open_issues(self, title: str) -> tuple[int, ...]: ...

    def create_issue(self, *, title: str, body: str, label: str) -> int: ...


@dataclass(frozen=True, slots=True)
class StepFailures:
    path: Path
    github: NoticeIssues
    now: Callable[[], datetime]

    def unexpected(self, exc: Exception) -> None:
        """想定していない失敗で落ちた: すぐに知らせる。"""
        self._notify(f"想定していない失敗（{type(exc).__name__}）")

    def expected(self, exc: Exception) -> None:
        """想定した失敗で終わった: 続いた時間を数え、`STEP_FAILURE_LIMIT` 以上なら知らせる。"""
        now = self.now()
        since = self._since()
        if since is None or since > now:
            try:
                write_json(self.path, {"since": format_time(now)})
            except OSError as error:
                _log(f"続いた時間の控えを書けない（数えられない）: {error}")
            return
        if now - since >= STEP_FAILURE_LIMIT:
            self._notify(
                f"想定した失敗（{type(exc).__name__}）で終わることが、{format_time(since)} から"
                "続いている"
            )

    def progressed(self) -> None:
        """1 歩が最後まで進んだ: 続いた時間の控えを消す。"""
        try:
            self.path.unlink(missing_ok=True)
        except OSError as error:
            _log(f"続いた時間の控えを消せない: {error}")

    def _since(self) -> datetime | None:
        try:
            return parse_time(json.loads(self.path.read_text(encoding="utf-8"))["since"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _notify(self, what: str) -> None:
        _log(f"1 歩が進まない: {what}")
        try:
            if self.github.open_issues(STEP_FAILED_NOTICE_TITLE):
                return
            self.github.create_issue(
                title=STEP_FAILED_NOTICE_TITLE,
                body=step_failed_body(what=what, at=format_time(self.now())),
                label=NOTICE_LABEL,
            )
        except Exception as error:  # noqa: BLE001 - 知らせの失敗で、元の失敗を隠さない
            _log(f"1 歩が進まない知らせを書けない（次の 1 歩でやり直す）: {error}")


def _log(text: str) -> None:
    print(text, file=sys.stderr)
