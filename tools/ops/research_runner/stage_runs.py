"""段の比較の段を Voyager Research Engine が Mac で起動するための部品（D45 §7.2 の表 2-A・§22）。

Voyager Research Engine の本体（`runner`）が使う、時計・プロセス・ネットワークに触れない部品だけを
置く:

- **設定**: `configs/runner/stages.yaml`。段の自動の起動を、人間が PR の merge で切れる。読むのは
  起動の直前の `origin/main` のファイル。無い・形が違えば `ToolFailure`（起動せずに待つ。黙って
  「起動しない」に倒さない）。
- **段の一覧**: 版 1 の事前登録の注記の項目 `stages`（番号・識別子・作れない理由だけ）。
- **段ごとの状態**: `runs/runner/state/stages/cards/<カード>.json`（カードの状態のファイルとは別の
  ファイル）。段の失敗の数え: `runs/runner/state/stages/launch.json`。どちらも成績を持たない（段の
  番号・終わり方・理由の識別子・秒・大きさだけ）。
- **段の終わりの読み方**: 終了コードと、結果のファイルの有無と、コマンドの出力の理由の識別子だけ
  から決める。結果のファイルの中身は読まない（大きさと SHA-256 だけ）。
- **台帳の段の行**: 行の種類・段の戦略の識別子・開始か終わりか・結果のファイルの SHA-256 だけを
  読む。
- **作業用のフォルダの片づけ**: `v1/stages/` の直下の `.work-` で始まるフォルダだけを消す。
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Final

import yaml

from tools.ops.hypothesis_cards.generate import prereg_note_path
from tools.ops.hypothesis_cards.repo import RepoView, ToolFailure
from tools.ops.research_runner.commands import LEDGER_ROOT
from tools.ops.research_runner.ledger_rows import STAGE_KIND, STAGE_PREFIX
from tools.ops.research_runner.state import write_json

__all__ = [
    "LOCKED",
    "NOT_BUILDABLE",
    "RESULT",
    "LEDGER_SWITCHES",
    "STAGE_SETTINGS_PATH",
    "STAGE_WORKTREE_PREFIX",
    "TABLE_DROPPED",
    "TABLE_REPORT",
    "TABLE_WAITING",
    "TABLE_WRITTEN",
    "UNAVAILABLE",
    "CardStages",
    "LedgerSwitch",
    "LaunchStreak",
    "ListedStage",
    "StageEntry",
    "StageStore",
    "clean_work_folders",
    "declared_reason",
    "executed_variants",
    "has_finished_stage",
    "launch_enabled",
    "ledger_version",
    "listed_stages",
    "read_output",
    "result_file",
    "stage_rows",
    "takes_ledger_root",
]

#: 段の自動の起動の設定。
STAGE_SETTINGS_PATH: Final = "configs/runner/stages.yaml"
#: 段だけの worktree の名前の頭（`.claude/worktrees/runner-stage-<カード>`）。
STAGE_WORKTREE_PREFIX: Final = "runner-stage-"
#: 段と表のコマンドの、最初の版のロックをほかの処理が持っていた終了コード（`run_stage.LOCKED` と同じ
#: 値。テストが同じ値を確かめる）。
LOCKED: Final = 3

#: 段の決着（D45 §7.2 の「全段の決着」の 3 つ）。`RESULT` は「コマンドが結果のファイルを残した」で、
#: 計算の失敗が書かれたファイルも含む（表は、ファイルの中身から「出せない」と書く）。
RESULT: Final = "result"
NOT_BUILDABLE: Final = "not_buildable"
UNAVAILABLE: Final = "unavailable"

#: 表とレポートの進み。
TABLE_WAITING: Final = "waiting"
TABLE_REPORT: Final = "report"
TABLE_WRITTEN: Final = "written"
TABLE_DROPPED: Final = "dropped"

_EXECUTION_LOCK: Final = "execution.lock"
_STAGES_DIR: Final = "stages"
_WORK_PREFIX: Final = ".work-"
#: コマンドの出力の、理由の識別子（行の終わりの全角の括弧の中）と、かかった秒。
_REASON: Final = re.compile(r"出せない — .*（([A-Z_]+)）$")
_NOT_BUILDABLE_LINE: Final = re.compile(r"^段 [0-2]: 作れない — ")
_SECONDS: Final = re.compile(r"^\s*時間: ([0-9]+(?:\.[0-9]+)?) 秒$")


# --- 試行台帳の行の形の版の切り替え --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LedgerSwitch:
    """試行台帳の行の形の、新しい版を足した切り替え 1 回（`commit` は、その版の行を読める最初の main
    のコミット）。"""

    version: int
    commit: str


#: 試行台帳の版の切り替えの並び（古い順。D45 §20.6.3、D46 §6.3 の 7）。段を起動するのは、実行中の
#: 計算がどれもこの全部のコミットを含むときだけ。**行の形の版を足す PR が main に入ったら、その
#: merge のコミットをここに 1 行足す**。足すまでは、main の台帳の版（`ledger_version`）とここの
#: 最後の版が違うので、段を起動せずに待つ。
LEDGER_SWITCHES: Final = (
    LedgerSwitch(5, "17e4295a4cda9e3654f26c88772830294aee09f1"),  # PR #703（段の行）
    # PR #713（比較の前提の 3 項目。ふつうの行が版 6、段の行が版 7。D09 §10.12.6）
    LedgerSwitch(7, "1195578f11ff7b153d268b275eb38a6db515168f"),
)
_LEDGER_SOURCE: Final = "src/odyssey_fx/evaluation/domain/search.py"
_LEDGER_VERSION: Final = re.compile(
    r"^TRIAL_LEDGER_SCHEMA_VERSION(?:_[0-9]+)?: Final = ([0-9]+)$", re.MULTILINE
)


def ledger_version(view: RepoView) -> int:
    """`view` の時点のプログラムが読み書きする、試行台帳の行の形の一番大きい版（定数の宣言を読む）。
    読めなければ `ToolFailure`。"""
    raw = view.read(_LEDGER_SOURCE)
    found = [] if raw is None else _LEDGER_VERSION.findall(raw.decode("utf-8", "replace"))
    if not found:
        raise ToolFailure(f"{_LEDGER_SOURCE} から試行台帳の行の形の版を読めない")
    return max(int(value) for value in found)


_STAGE_COMMAND_SOURCE: Final = "tools/ops/hypothesis_cards/cli.py"


def takes_ledger_root(view: RepoView) -> bool:
    """`view` の時点の段のコマンドが、台帳の場所を渡す引数を知っているか（ソースの文字列で見る。
    D71 §7.6 の 110）。"""
    return f'"{LEDGER_ROOT}"'.encode() in (view.read(_STAGE_COMMAND_SOURCE) or b"")


# --- 設定と段の一覧 ------------------------------------------------------------------------


def launch_enabled(view: RepoView) -> bool:
    """段を自動で起動するか。読めない・形が違えば `ToolFailure`。"""
    raw = view.read(STAGE_SETTINGS_PATH)
    if raw is None:
        raise ToolFailure(f"{STAGE_SETTINGS_PATH} が無い")
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ToolFailure(f"{STAGE_SETTINGS_PATH} を読めない: {type(exc).__name__}") from exc
    if (
        not isinstance(data, dict)
        or set(data) != {"schema_version", "enabled"}
        or type(data["schema_version"]) is not int
        or data["schema_version"] != 1
        or not isinstance(data["enabled"], bool)
    ):
        raise ToolFailure(
            f"{STAGE_SETTINGS_PATH} は schema_version: 1 と enabled（true か false）の 2 項目だけ"
        )
    return data["enabled"]


@dataclass(frozen=True, slots=True)
class ListedStage:
    """事前登録の記録の段 1 つ（`buildable` は、作れない理由が無いこと）。"""

    number: int
    strategy_id: str
    buildable: bool


def listed_stages(view: RepoView, card_id: str) -> tuple[ListedStage, ...]:
    """版 1 の事前登録の注記にある段の一覧（無いカードは空）。形が違えば `ToolFailure`。

    固定済みの押し目のカードの段は別のファイルにあり、ここには現れない（Voyager Research Engine は
    実行しない。D45 §21.2 の 18）。
    """
    path = prereg_note_path(card_id, 1)
    raw = view.read(path)
    if raw is None:
        return ()
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ToolFailure(f"{path} を読めない: {type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise ToolFailure(f"{path} の最上位が mapping でない")
    if "stages" not in data:
        return ()
    try:
        found = tuple(
            ListedStage(int(item["number"]), str(item["strategy_id"]), item["reason"] is None)
            for item in data["stages"]["items"]
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolFailure(f"{path} の段の一覧の形が違う") from exc
    if not 1 <= len(found) <= 3 or [item.number for item in found] != list(range(len(found))):
        raise ToolFailure(f"{path} の段の番号が 0 からの 1〜3 個でない")
    return found


# --- 段ごとの状態 --------------------------------------------------------------------------


@dataclass(slots=True)
class StageEntry:
    """段 1 つの状態。`settled` が空の間は、まだ決まっていない（待ちか実行中）。"""

    strategy_id: str
    settled: str | None = None
    #: 「出せない」の理由の識別子（表を作る時に、台帳の行と結果のファイルで確かめ直す）。
    reason: str | None = None
    #: 起動したか（起動の直前に書く。プロセスの記録が無ければ、起動の前に止まったとみなして戻す）。
    launched: bool = False
    started_at: str | None = None
    ended_at: str | None = None
    exit_code: int | None = None
    seconds: float | None = None
    result_bytes: int | None = None
    #: 起動の前に、台帳にもうあったこの段の行の数。
    prior_rows: int = 0
    #: 起動の用意（worktree）に続けて失敗した数。
    failed_preparations: int = 0


@dataclass(slots=True)
class CardStages:
    """カード 1 枚の段の比較の状態（D45 §7.2 の表 2-A の T1〜T4）。"""

    card: str
    stages: dict[str, StageEntry] = field(default_factory=dict)
    table: str = TABLE_WAITING
    #: 起動の前の検査に通った、最初の版のコミット。
    commit: str | None = None
    #: ロックが取れなかった後に、次に起動してよい時刻。
    retry_after: str | None = None
    #: 終わった段の作業用のフォルダを、まだ片づけていないか。
    unclean: bool = False

    @property
    def all_settled(self) -> bool:
        return all(item.settled is not None for item in self.stages.values())

    @property
    def done(self) -> bool:
        return self.all_settled and self.table in {TABLE_WRITTEN, TABLE_DROPPED}

    def next_stage(self) -> int | None:
        """次に起動する段（番号の小さい順。全部決まっていれば `None`）。"""
        waiting = [int(key) for key, item in self.stages.items() if item.settled is None]
        return min(waiting, default=None)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> CardStages:
        values = {item.name: data[item.name] for item in fields(cls) if item.name in data}
        values["stages"] = {
            key: StageEntry(
                **{item.name: value[item.name] for item in fields(StageEntry) if item.name in value}
            )
            for key, value in data["stages"].items()
        }
        return cls(**values)


@dataclass(slots=True)
class LaunchStreak:
    """同じ理由で段が失敗したカードの並び（段が 1 つ成功したら空に戻す）。"""

    reason: str | None = None
    cards: list[str] = field(default_factory=list)

    def fail(self, card_id: str, reason: str) -> None:
        """同じカードの同じ理由は 1 回と数える（起動し直しても数が増えない）。"""
        if self.reason != reason:
            self.reason, self.cards = reason, []
        if card_id not in self.cards:
            self.cards.append(card_id)

    @property
    def over(self) -> bool:
        return len(self.cards) >= 2


@dataclass(frozen=True, slots=True)
class StageStore:
    """`runs/runner/state/stages/` の読み書き。読めないファイルは `ToolFailure`。"""

    root: Path

    def _read(self, path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise ToolFailure(f"{path.name}（段の比較の状態）を読めない: {exc}") from exc

    def _path(self, card_id: str) -> Path:
        return self.root / "cards" / f"{card_id}.json"

    def load(self, card_id: str) -> CardStages | None:
        data = self._read(self._path(card_id))
        try:
            return None if data is None else CardStages.from_json(data)
        except (AttributeError, KeyError, TypeError) as exc:
            raise ToolFailure(f"{card_id} の段の比較の状態の形が違う") from exc

    def save(self, record: CardStages) -> None:
        write_json(self._path(record.card), record.to_json())

    def streak(self) -> LaunchStreak:
        data = self._read(self.root / "launch.json")
        if data is None:
            return LaunchStreak()
        try:
            return LaunchStreak(data["reason"], [str(item) for item in data["cards"]])
        except (KeyError, TypeError) as exc:
            raise ToolFailure("段の失敗の数えの形が違う") from exc

    def save_streak(self, streak: LaunchStreak) -> None:
        write_json(self.root / "launch.json", asdict(streak))


# --- 段の終わりの読み方 --------------------------------------------------------------------


def result_file(version_dir: Path, number: int) -> Path | None:
    """今の結末の記録に対する、段の結果のファイル（無ければ `None`）。"""
    try:
        outcome = hashlib.sha256((version_dir / "experiment_outcome.json").read_bytes()).hexdigest()
    except OSError as exc:
        raise ToolFailure(f"最初の版の結末の記録を読めない: {type(exc).__name__}") from exc
    path = version_dir / _STAGES_DIR / f"stage{number}" / f"{outcome}.json"
    return path if path.is_file() else None


def executed_variants(version_dir: Path) -> int:
    """最初の版が実行した組の数（時間の見積もりに使う。読めなければ、長い側の 2）。"""
    try:
        data = json.loads((version_dir / "experiment_outcome.json").read_text(encoding="utf-8"))
        return 1 if data["search"]["variants"]["candidate"] is None else 2
    except (OSError, ValueError, KeyError, TypeError):
        return 2


@dataclass(frozen=True, slots=True)
class StageOutput:
    """段のコマンドの出力から読む物（成績は読まない）。"""

    reason: str | None = None
    not_buildable: bool = False
    seconds: float | None = None


def read_output(state_dir: Path) -> StageOutput:
    try:
        lines = (state_dir / "output.log").read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return StageOutput()
    reasons = [found.group(1) for line in lines if (found := _REASON.search(line)) is not None]
    seconds = [
        float(found.group(1)) for line in lines if (found := _SECONDS.match(line)) is not None
    ]
    return StageOutput(
        reason=reasons[-1] if reasons else None,
        not_buildable=any(_NOT_BUILDABLE_LINE.match(line) for line in lines),
        seconds=seconds[-1] if seconds else None,
    )


# --- 台帳の段の行 --------------------------------------------------------------------------


def _stage_entries(data: bytes | None) -> Iterator[dict[str, Any]]:
    """段の行（行の種類 `STAGE`。カードの行の実行し直しの行も含む）。台帳の順。"""
    for line in (data or b"").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        entry = item.get("entry") if isinstance(item, dict) else None
        if isinstance(entry, dict) and entry.get("kind") == STAGE_KIND:
            yield entry


def has_finished_stage(data: bytes | None) -> bool:
    """台帳に、段（`<実験の名前>_stage<番号>` の戦略）の終わりの行が 1 つでもあるか。

    カードの行の実行し直しも同じ種類の行を書くが、戦略がカードの物なので数えない（押し目では、段より
    先にこの行が main に入る）。始めの行だけの段（途中で止まった手の実行）も数えない。
    """
    for entry in _stage_entries(data):
        name = str(entry.get("experiment_name")).removeprefix(STAGE_PREFIX)
        strategies = {f"{name}_stage{number}" for number in range(3)}
        if entry.get("event") == "FINISHED" and entry.get("strategy_id") in strategies:
            return True
    return False


def stage_rows(data: bytes | None, strategy_id: str) -> list[tuple[str, str | None]]:
    """この段の戦略の行の（開始か終わりか、結果のファイルの SHA-256）。台帳の順。"""
    found: list[tuple[str, str | None]] = []
    for entry in _stage_entries(data):
        if entry.get("strategy_id") != strategy_id:
            continue
        digest = entry.get("stage_result_digest")
        value = digest.get("hex") if isinstance(digest, dict) else digest
        found.append((str(entry.get("event")), value if isinstance(value, str) else None))
    return found


def declared_reason(entry: StageEntry, result: Path | None, ledger: bytes | None) -> str | None:
    """表を作るコマンドに渡す「出せない」の理由（渡さないなら `None`）。

    コマンドは、理由を台帳の行と結果のファイルの有無で照らす（D45 §21.2 の 30）ので、main に入った
    台帳 `ledger` から決め直す。
    """
    if entry.settled == NOT_BUILDABLE:
        return None
    rows = stage_rows(ledger, entry.strategy_id)
    if result is not None:
        digest = hashlib.sha256(result.read_bytes()).hexdigest()
        return None if ("FINISHED", digest) in rows else "RESULT_NOT_RECORDED"
    events = {event for event, _ in rows[entry.prior_rows :]}
    if entry.launched and events == {"STARTED"}:
        return "STOPPED_MIDWAY"
    return entry.reason or "TOOL_FAILED"


# --- 作業用のフォルダの片づけ --------------------------------------------------------------


@contextmanager
def _unlocked(version_dir: Path) -> Iterator[bool]:
    """最初の版のロックを持つ処理が無いか（無ければ、抜けるまで自分が持つ）。"""
    try:
        handle = os.open(version_dir / _EXECUTION_LOCK, os.O_RDWR)
    except FileNotFoundError:
        yield True  # ロックのファイルが無い = どの処理もまだ始めていない
        return
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(handle)


def clean_work_folders(repo: Path, version_dir: Path) -> None:
    """止まった段が残した作業用のフォルダ（`v1/stages/.work-*`）を消す。消せなければ `OSError`。

    呼び出し側が、段のプロセスの組が消えたことを確かめてから呼ぶ。ほかの処理が最初の版のロックを
    持っている間（手で実行した段など）は消さない。リンクはたどらない。
    """
    stages = version_dir / _STAGES_DIR
    place = repo
    for part in stages.relative_to(repo).parts:
        place /= part
        if place.is_symlink():
            raise OSError(f"{place.name} がリンクなので片づけない")
    if not stages.is_dir():
        return
    with _unlocked(version_dir) as free:
        if not free:
            raise OSError("ほかの処理が最初の版のロックを持っている")
        with os.scandir(stages) as found:
            work = [
                Path(item.path)
                for item in found
                if item.name.startswith(_WORK_PREFIX) and item.is_dir(follow_symlinks=False)
            ]
        for path in work:
            shutil.rmtree(path)
