"""図の作成の記録と台本の保存先（D41 §4.8 の表 2-4、仮置き 10・26・27・28）。

保存先は `runs/runner/figures/`（版管理の外。メインの worktree の `runs/` の下）。カードごとに 2 つ:

- 台本 `<カード>.figure.yaml`: Voyager Research Engine が図の書き手の出力を機械の検査に通し、
  `card_sha256` を入れてから置く（仮置き 10）。カードの移動（queue → taken → done）に
  合わせて動かさない。
- 図の作成の記録 `<カード>.status.json`（仮置き 27。項目は実装 PR 3 の仮置き）:

  - `schema_version`: 1。`card`: カードの識別子。
  - `state`: `running`（作成中）・`needed`（要る。前の試みが失敗した）・`done`（できた）・
    `gave_up`（諦めた）。
  - `attempts`: 今の作成の回で使った試みの数（作成中はその試みを含む。上限 `MAX_ATTEMPTS`）。
  - `result`: 最後の試みの結果の識別子（`RESULTS`。作成中・まだ無いときは `null`）。
  - `failed_items`: 検査に落ちた項目の鍵（`tools.cards.figure_script.ITEM_LABELS` の鍵）。
  - `failures`: 検査に落ちた項目の文（「台本の形: …」。2 回目のエージェント入力用ディレクトリの
    `previous_check.md` に入れる）。
  - `detail`: 検査の外の失敗の短い説明（時間切れなど）。
  - `card_sha256`: できたときの、台本を作ったカードの SHA-256。
  - `previous`: 作成中の試みに渡した 1 回目の失敗の中身（2 回目の試みだけ）。
  - `started_at`・`updated_at`: 作成中の試みを起動した時刻・記録を書いた時刻（UTC）。

カードの状態（`CardState`）の形は変えない（終わったカードも扱えるように。仮置き 27）。記録は
成績の数値・実在の値を持たない（識別子・時刻・数・検査の項目の名前と理由だけ）。
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.state import write_json

__all__ = [
    "DONE",
    "GAVE_UP",
    "MAX_ATTEMPTS",
    "NEEDED",
    "RESULTS",
    "RESULT_BOUNDARY",
    "RESULT_CHECK_FAILED",
    "RESULT_DONE",
    "RESULT_LAUNCH_FAILED",
    "RESULT_LOST",
    "RESULT_QUESTION",
    "RESULT_WORKER_FAILED",
    "RUNNING",
    "FigureRecord",
    "FigureStore",
    "ResetOutcome",
    "order_candidates",
    "reset_figure",
    "valid_card_id",
]

#: 1 枚につき試みる数（仮置き 26）。
MAX_ATTEMPTS: Final = 2
#: 記録の状態（表 2-4 の行。「要る・試み 0」は記録が無い、または `needed` で試み 0）。
RUNNING: Final = "running"
NEEDED: Final = "needed"
DONE: Final = "done"
GAVE_UP: Final = "gave_up"
STATES: Final = frozenset({RUNNING, NEEDED, DONE, GAVE_UP})
#: 試みの結果の識別子（進行状況の画面・読み戻しの「作るのを諦めた: <理由の識別子>」に出す）。
RESULT_DONE: Final = "FIGURE_DONE"
RESULT_CHECK_FAILED: Final = "FIGURE_CHECK_FAILED"
RESULT_QUESTION: Final = "FIGURE_QUESTION"
RESULT_WORKER_FAILED: Final = "FIGURE_WORKER_FAILED"
RESULT_LOST: Final = "FIGURE_WORKER_LOST"
RESULT_BOUNDARY: Final = "FIGURE_BOUNDARY_BROKEN"
RESULT_LAUNCH_FAILED: Final = "FIGURE_LAUNCH_FAILED"
#: 結果の識別子 → 図の書き手への 2 回目の材料・人に見せる短い説明。
RESULTS: Final = {
    RESULT_DONE: "できた",
    RESULT_CHECK_FAILED: "機械の検査に落ちた",
    RESULT_QUESTION: "規則の読み方が割れて、台本を書かずに問いを返した",
    RESULT_WORKER_FAILED: (
        "エージェントが台本を出さずに終わった（時間切れ・回数の上限・出力の形など）"
    ),
    RESULT_LOST: "エージェントが結果を残さずに消えた（Voyager Research Engine の再起動など）",
    RESULT_BOUNDARY: (
        "エージェント入力用ディレクトリの写しが変わった"
        "（エージェント入力用ディレクトリの境目の破れ）"
    ),
    RESULT_LAUNCH_FAILED: "エージェントを起動できなかった",
}
SCHEMA_VERSION: Final = 1
SCRIPT_SUFFIX: Final = ".figure.yaml"
STATUS_SUFFIX: Final = ".status.json"
_CARD_ID: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,127}")


def valid_card_id(card_id: str) -> bool:
    """保存先のファイル名に使えるカードの識別子か（エージェント入力用ディレクトリの外に届く名前を
    作らない）。"""
    return bool(_CARD_ID.fullmatch(card_id))


@dataclass(slots=True)
class FigureRecord:
    """図の作成の記録 1 枚（仮置き 27）。"""

    card: str
    state: str
    attempts: int = 0
    result: str | None = None
    failed_items: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    detail: str | None = None
    card_sha256: str | None = None
    previous: str | None = None
    started_at: str | None = None
    updated_at: str = ""
    schema_version: int = SCHEMA_VERSION

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        version = data.pop("schema_version")
        return {"schema_version": version, **data}

    @classmethod
    def from_json(cls, data: object) -> FigureRecord:
        if not isinstance(data, dict):
            raise ValueError("記録が mapping でない")
        known = {item.name for item in fields(cls)}
        values = {key: value for key, value in data.items() if key in known}
        record = cls(**values)
        if (
            record.schema_version != SCHEMA_VERSION
            or not isinstance(record.card, str)
            or record.state not in STATES
            or isinstance(record.attempts, bool)
            or not isinstance(record.attempts, int)
            or not 0 <= record.attempts <= MAX_ATTEMPTS
        ):
            raise ValueError("記録の形が違う")
        return record

    def previous_text(self) -> str:
        """2 回目のエージェント入力用ディレクトリの `previous_check.md`（1 回目の失敗の中身。
        成績を含まない。仮置き 26）。"""
        label = RESULTS.get(self.result or "", self.result or "不明")
        lines = [
            "# 1 回目の試みの失敗の中身",
            "",
            f"結果: {label}（{self.result}）",
        ]
        if self.detail:
            lines.append(f"説明: {self.detail}")
        if self.failures:
            lines.extend(["", "検査に落ちた項目（名前: 理由）:", ""])
            lines.extend(f"- {line}" for line in self.failures)
        lines.extend(
            [
                "",
                "この中身を読んで台本を直し、./bin/check で検査してから終える。",
            ]
        )
        return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class FigureStore:
    """`runs/runner/figures/` の読み書き。"""

    root: Path

    def script_path(self, card_id: str) -> Path:
        return self.root / f"{self._name(card_id)}{SCRIPT_SUFFIX}"

    def status_path(self, card_id: str) -> Path:
        return self.root / f"{self._name(card_id)}{STATUS_SUFFIX}"

    @staticmethod
    def _name(card_id: str) -> str:
        if not valid_card_id(card_id):
            raise ToolFailure(f"カードの識別子が保存先の名前でない: {card_id!r}")
        return card_id

    def _plain_root(self) -> bool:
        """保存先が無い（まだ何も無い）か、リンクでない普通のディレクトリか。"""
        try:
            mode = os.lstat(self.root).st_mode
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise ToolFailure("図の保存先がディレクトリでない")
        return True

    def load(self, card_id: str) -> FigureRecord | None:
        """記録（無ければ `None`。読めない・形が違えば `ToolFailure`）。"""
        path = self.status_path(card_id)
        if not self._plain_root() or not os.path.lexists(path):
            return None
        try:
            if stat.S_ISLNK(os.lstat(path).st_mode):
                raise ValueError("リンク")
            record = FigureRecord.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError) as exc:
            raise ToolFailure(f"図の作成の記録を読めない: {path.name}") from exc
        if record.card != card_id:
            raise ToolFailure(f"図の作成の記録のカードが違う: {path.name}")
        return record

    def save(self, record: FigureRecord) -> None:
        path = self.status_path(record.card)
        self.root.mkdir(parents=True, exist_ok=True)
        self._plain_root()
        write_json(path, record.to_json())

    def cards(self) -> tuple[str, ...]:
        """記録のあるカードの識別子（名前の順）。"""
        if not self._plain_root():
            return ()
        found = []
        for child in self.root.iterdir():
            name = child.name
            if name.endswith(STATUS_SUFFIX):
                card_id = name[: -len(STATUS_SUFFIX)]
                if valid_card_id(card_id):
                    found.append(card_id)
        return tuple(sorted(found))

    def running(self) -> list[FigureRecord]:
        """作成中の記録（読めない記録は飛ばす。呼び手は `unreadable` で名前を知る）。"""
        return [record for record in self.records() if record.state == RUNNING]

    def records(self) -> list[FigureRecord]:
        return [record for _, record in self._each() if record is not None]

    def unreadable(self) -> tuple[str, ...]:
        """読めない記録のカードの識別子。"""
        return tuple(card_id for card_id, record in self._each() if record is None)

    def _each(self) -> Iterator[tuple[str, FigureRecord | None]]:
        for card_id in self.cards():
            try:
                yield card_id, self.load(card_id)
            except ToolFailure:
                yield card_id, None

    def has_script(self, card_id: str) -> bool:
        path = self.script_path(card_id)
        try:
            return stat.S_ISREG(os.lstat(path).st_mode)
        except FileNotFoundError:
            return False

    def place_script(self, card_id: str, data: bytes) -> None:
        """台本を置く（一時名に書いてから置き換える。前の台本はこのときまで残す）。"""
        path = self.script_path(card_id)
        self.root.mkdir(parents=True, exist_ok=True)
        self._plain_root()
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def remove_status(self, card_id: str) -> None:
        """記録だけを消す（起動の前に書いた「作成中」の印を、起動しなかったときに外す）。"""
        self.status_path(card_id).unlink(missing_ok=True)

    def remove(self, card_id: str) -> tuple[str, ...]:
        """台本と記録を消し、消したファイルの名前を返す（作り直し。仮置き 28）。"""
        removed = []
        for path in (self.script_path(card_id), self.status_path(card_id)):
            if os.path.lexists(path):
                path.unlink()
                removed.append(path.name)
        return tuple(removed)


@dataclass(frozen=True, slots=True)
class ResetOutcome:
    """`figures-reset` の結果。`removed` は消したファイルの名前（空なら消すものが無かった）。"""

    removed: tuple[str, ...] = ()
    #: 1 歩が実行中で何もしなかった。
    busy: bool = False
    #: 作成中なので受け付けなかった（表 2-4 の「作成中」×「作り直しのコマンド」）。
    running: bool = False


def reset_figure(
    store: FigureStore,
    card_id: str,
    *,
    lock_path: Path,
    events_path: Path,
    now: Callable[[], datetime],
    alive: Callable[[int], bool],
) -> ResetOutcome:
    """台本と図の作成の記録を消し、次の空きで作り直させる（仮置き 28。人間か司令塔が呼ぶ）。

    1 歩のロックが取れなければ何もしない（実行中の 1 歩と同時に記録を書かない）。作成中なら
    受け付けない。読めない記録も消す（作り直しの手段）。カードの識別子が保存先の名前でなければ
    `ToolFailure`。出来事の記録に `figures_reset`（カードと消したファイルの名前）を 1 行足す。
    """
    from tools.ops.research_runner.events import EventLog
    from tools.ops.research_runner.lock import StepLock

    store.status_path(card_id)  # 名前の検査（違えば `ToolFailure`）
    lock = StepLock(lock_path, now, alive)
    if not lock.acquire():
        return ResetOutcome(busy=True)
    try:
        try:
            record = store.load(card_id)
        except ToolFailure:
            record = None  # 読めない記録は消してよい（作成中かどうか読めないが、作り直しの手段）
        if record is not None and record.state == RUNNING:
            return ResetOutcome(running=True)
        removed = store.remove(card_id)
        if removed:
            EventLog(events_path).add(now(), "figures_reset", card=card_id, removed=list(removed))
        return ResetOutcome(removed=removed)
    finally:
        lock.release()


def order_candidates(state_cards: Sequence[str], done_cards: Sequence[str]) -> list[str]:
    """図の書き手を起動するカードを選ぶ順（仮置き 25）。

    Voyager Research Engine の状態にあるカード（取り出した順。古い順）→ `research/hypotheses/done/`
    の終わったカードのうち状態に無いもの（識別子の日付の古い順、同じ日は識別子の順。実装 PR 3 の
    仮置き）。
    """
    seen = set(state_cards)
    rest = sorted((card for card in done_cards if card not in seen), key=_date_key)
    return [*dict.fromkeys(state_cards), *rest]


def _date_key(card_id: str) -> tuple[str, str]:
    """識別子 `<口>-<YYYYMMDD>-<題>` の日付（形が違えば後ろに回す）と識別子。"""
    parts = card_id.split("-", 2)
    date = parts[1] if len(parts) >= 2 and re.fullmatch(r"[0-9]{8}", parts[1]) else "99999999"
    return date, card_id
