"""進行状況の画面の材料（D41 §3.3・§3.5・§3.6）。

- **読むもの**: Voyager Research Engine の状態（`runs/runner/state/`。全体・カード・場所の記録・
  比較の基準の記録）・出来事の記録の `card_finished` の時刻とカード・仮説カードキューのカードの
  名前と通貨・最近終わったカードの通貨（状態に無いときだけ `done/` のカードの `symbol`。D43 §11.2
  の P6）・枠と上限の設定。状態の読み口（`StateStore`・`PlaceStore`・`BaselineStore`）を
  import して使い、状態のファイルには書かない（読むだけ）。比較の基準は Mac の枠の数にだけ
  入れ、行は出さない（D41 §3.2 の 3）。
- **計算の見込み**（D43 §7.2、仮置き 28・29、実装 PR 3）: 外の仕事の記録
  （`runs/runner/state/cloud/jobs/`。`JobStore`。成績を持たない）と計算機の設定
  （`configs/runner/compute.yaml` の単価と月の上限）を読み、今月（UTC）の数え（`month_spend`。
  月の上限の判定と同じ数え）とカードごとの使った分（`job_cost` の 1 つ目の合計）を出す。数えの
  式は Voyager Research Engine の `cloud.py` のものをそのまま使う（ここでは数え直さない）。
  記録には書かない。AWS で稼働中の計算機の台数（D41 §3.2 の 3）も、1 回で読んだ同じ記録から数える。
- **実際の請求**（D43 §7.1・§7.3、実装 PR 4）: 請求の記録（`runs/viewer/aws_bill.json`。
  `tools.viewer.aws_bill` が 1 日 1 回書く）を読み、実際の請求と月末の請求見込みの 2 つの箱の形
  （`aws_bill.bill_view`）にする。ここでは AWS を呼ばない（呼ぶのは `progress_page.tick`）。
- **読まないもの**: 版のディレクトリ・run の詳細・台帳・作業用の写しの中身（D41 §8）。出来事の
  記録の `outcome`（終わり方）も画面に出さない。
- **段の記録**（`runs/viewer/progress_seen.json`。仮置き 7、表 2-1）: カードごとに「見た（版, 段）の
  組」と「初めて見た時刻」を持ち、この段に入ってからの経過を数える。
- **入力の指紋**（仮置き 14・23、表 2-3）: 研究の画面と読み戻しを作り直すかを決める。手元の画面
  （`progress_fingerprint_local.json`）と写しの画面（`progress_fingerprint_store.json`。実装
  PR 5）で別々に持つ。5 つ目の部分として Voyager Research Engine の状態のカードの区分（進行中・
  待ち・それ以外）を入れる（D43 §5.3、実装 PR 2。一覧の行の状態が変わったら作り直す）。
- **写しのルートディレクトリ**（D41 の仮置き 16）: 作業用の写しのルートディレクトリは Voyager
  Research Engine と同じ設定（`configs/runner/compute.yaml` の `aws.workcopy_root`。研究の保存先
  `aws.research_bucket` があるときだけ。`cli.cloud_ports` と同じ条件）から引き、取ってきた時刻は
  写しのルートディレクトリの記録（`workcopy.fetched_at`）から読む。写しの中のほかのファイルは
  開かない。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from odyssey_fx.app.config.loader import ConfigError, load_yaml_mapping
from tools.cards.readback import is_card_file_name
from tools.ops.hypothesis_cards.card import MOUTHS
from tools.ops.hypothesis_cards.repo import DirView, ToolFailure
from tools.ops.research_runner.baseline_state import BaselinePhase, BaselineStore
from tools.ops.research_runner.cloud import (
    JobRecord,
    JobStore,
    MonthSpend,
    job_cost,
    month_of,
    month_spend,
)
from tools.ops.research_runner.compute import (
    PLACE_AWS,
    ComputeSettings,
    PlaceStore,
    load_compute,
)
from tools.ops.research_runner.intake import mouth_limits, mouth_of_card
from tools.ops.research_runner.resources import MAX_SLOTS
from tools.ops.research_runner.screening import VERDICT_DROP
from tools.ops.research_runner.state import (
    CardPhase,
    CardState,
    GlobalPhase,
    StateStore,
    format_time,
    parse_time,
    write_json,
)
from tools.ops.research_runner.workcopy import fetched_at
from tools.viewer.aws_bill import BILL_FILE, BillView, bill_view, load_record
from tools.viewer.card_states import fingerprint_part as runner_card_classes
from tools.viewer.names import planner_label
from tools.viewer.style import PROGRESS_PAGE, SCREEN_PAGE, STORE_ROOT, VIEWER_DIR

__all__ = [
    "BANDS",
    "STALE_AFTER",
    "CardRow",
    "Costs",
    "FingerprintError",
    "Finished",
    "Paths",
    "Queued",
    "RunnerSummary",
    "Seen",
    "SeenBook",
    "Snapshot",
    "band_of",
    "collect",
    "fingerprint_local",
    "fingerprint_store",
    "load_seen",
    "store_root",
    "update_seen",
]

#: 5 つの大きな段（仮置き 6）。C0 は仮説カードキューの欄、C13 は「止まっているカード」の表に出す。
BANDS: Final = ("準備", "実行", "記録・分析", "審査", "終わり")
_BAND_OF: Final[Mapping[CardPhase, int]] = {
    CardPhase.C1: 0,
    CardPhase.C2: 0,
    # 事前スクリーニング（D46 §8.2）は版 1 の起動の前なので「準備」に数える（決定 D46-L12）。
    CardPhase.CS1: 0,
    CardPhase.CS2: 0,
    CardPhase.C3: 0,
    CardPhase.C4: 1,
    CardPhase.C5: 1,
    CardPhase.C6: 2,
    # 段の比較（D45 §7.2・§22）は、版 1 の記録の後・分析の前なので「記録・分析」に数える。
    CardPhase.CT: 2,
    CardPhase.C7: 2,
    CardPhase.C8: 2,
    CardPhase.C9: 2,
    CardPhase.C10: 3,
    CardPhase.C11: 3,
    CardPhase.C12: 3,
    CardPhase.C14: 4,
}
#: Voyager Research Engine の 1 歩が来ていないと見なす長さ（1 歩は 5 分ごと。3 回分。仮置き 8）。
#: ツールが止まっていた間の経過を「目安」とする長さにも使う。
STALE_AFTER: Final = timedelta(minutes=15)
#: 最近終わったカードの件数（D41 §3.2 の 6）。
RECENT_FINISHED: Final = 5


def band_of(phase: CardPhase) -> int | None:
    """大きな段の番号（C0・C13 は `None`）。"""
    return _BAND_OF.get(phase)


@dataclass(frozen=True, slots=True)
class Paths:
    """メインの worktree の中の保存先（D41 §3.3・§3.4。どれも git 管理外の `runs/` の下か
    版管理の中）。"""

    repo: Path

    @property
    def state(self) -> Path:
        return self.repo / "runs" / "runner" / "state"

    @property
    def events(self) -> Path:
        return self.repo / "runs" / "runner" / "log" / "events.jsonl"

    @property
    def viewer(self) -> Path:
        return self.repo / VIEWER_DIR

    @property
    def store_out(self) -> Path:
        """写しの画面の保存先のルートディレクトリ（`runs/viewer_store`。D41 の仮置き 16。写しの
        中には書かない）。"""
        return self.repo / STORE_ROOT

    @property
    def store_viewer(self) -> Path:
        """写しの画面の研究の画面のフォルダ（`runs/viewer_store/runs/viewer`）。"""
        return self.store_out / VIEWER_DIR

    @property
    def page(self) -> Path:
        return self.viewer / PROGRESS_PAGE

    @property
    def seen(self) -> Path:
        return self.viewer / "progress_seen.json"

    @property
    def fingerprint_local(self) -> Path:
        return self.viewer / "progress_fingerprint_local.json"

    @property
    def fingerprint_store(self) -> Path:
        return self.viewer / "progress_fingerprint_store.json"

    @property
    def cloud(self) -> Path:
        """外の仕事の記録と場所の記録の保存先（Voyager Research Engine の `Paths.cloud_dir` と同じ
        場所）。"""
        return self.state / "cloud"

    @property
    def bill(self) -> Path:
        """請求の記録（D43 の仮置き 35。進行状況の画面の隣。git 管理外）。"""
        return self.viewer / BILL_FILE

    @property
    def compute(self) -> Path:
        return self.repo / "configs" / "runner" / "compute.yaml"

    @property
    def log(self) -> Path:
        return self.viewer / "progress.log"

    @property
    def queue(self) -> Path:
        return self.repo / "research" / "hypotheses" / "queue"

    @property
    def done(self) -> Path:
        return self.repo / "research" / "hypotheses" / "done"


# --- 段の記録（表 2-1） --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Seen:
    """1 枚のカードの「見た（版, 段）の組」と、初めて見た時刻。`rough` は経過が目安であること。"""

    version: int
    phase: str
    since: str
    rough: bool


@dataclass(frozen=True, slots=True)
class SeenBook:
    updated_at: str | None
    cards: Mapping[str, Seen]


def load_seen(path: Path) -> SeenBook | None:
    """段の記録（無い・読めない・壊れているときは `None`。表 2-1 の「記録が無い」として扱う）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        cards = {
            str(card_id): Seen(
                version=int(item["version"]),
                phase=str(item["phase"]),
                since=format_time(parse_time(str(item["since"]))),
                rough=bool(item["rough"]),
            )
            for card_id, item in data["cards"].items()
        }
        updated = data.get("updated_at")
        updated_at = None if updated is None else format_time(parse_time(str(updated)))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return SeenBook(updated_at=updated_at, cards=cards)


def save_seen(path: Path, book: SeenBook) -> None:
    write_json(
        path,
        {
            "updated_at": book.updated_at,
            "cards": {
                card_id: {
                    "version": seen.version,
                    "phase": seen.phase,
                    "since": seen.since,
                    "rough": seen.rough,
                }
                for card_id, seen in sorted(book.cards.items())
            },
        },
    )


def update_seen(
    book: SeenBook | None,
    observed: Mapping[str, tuple[int, str] | None],
    now: datetime,
) -> SeenBook:
    """表 2-1 の遷移。`observed` はカード → 読んだ（版, 段）（状態を読めないカードは `None`）。

    - 前回と同じ組: 記録を残す。違う組・初めてのカード: 今の時刻で記録し直す。
    - 状態を読めないカード: 前回の記録を残す（無ければ記録しない）。
    - `observed` に無いカード（Voyager Research Engine の状態から消えた）: 記録を消す。
    - 記録が無い・前回の記録から `STALE_AFTER` より長く空いた（ツールが止まっていた）とき、
      今回新しく記録する組は経過が目安（`rough`）。
    """
    previous = {} if book is None else dict(book.cards)
    gap = book is None or book.updated_at is None or now - parse_time(book.updated_at) > STALE_AFTER
    cards: dict[str, Seen] = {}
    for card_id, pair in observed.items():
        old = previous.get(card_id)
        if pair is None:
            if old is not None:
                cards[card_id] = old
            continue
        version, phase = pair
        if old is not None and (old.version, old.phase) == (version, phase):
            cards[card_id] = old
        else:
            cards[card_id] = Seen(version, phase, format_time(now), rough=gap)
    return SeenBook(updated_at=format_time(now), cards=cards)


# --- 画面の材料 ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CardRow:
    """動いているカード・止まっているカードの 1 行。`phase` が `None` なら状態を読めない。"""

    card_id: str
    symbol: str
    version: int
    place: str | None
    phase: CardPhase | None
    elapsed: timedelta | None
    rough: bool
    estimate_seconds: int | None
    reasons: tuple[str, ...]
    issues: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Queued:
    card_id: str
    symbol: str


@dataclass(frozen=True, slots=True)
class Finished:
    """最近終わったカード（D43 §11.2 の P6）。`symbol` は Voyager Research Engine の状態か
    `done/` のカードから（読めなければ空）、`place` は場所の記録から（読めなければ `None`）。"""

    card_id: str
    at: datetime
    symbol: str = ""
    place: str | None = None
    #: 事前スクリーニングで落ちて終わったか（D46 §9.2、決定 D46-P22・D46-N8）。
    screened_out: bool = False


@dataclass(frozen=True, slots=True)
class Intake:
    """始めたカードの枚数の上限の 1 つの口（`cap` が `None` なら上限なし）。

    `label` は立案者の画面の言葉（「岩﨑」「AI」。D43 の決定 9）、`mouth` はカードの口の値。
    """

    label: str
    used: int
    cap: int | None
    mouth: str = ""

    @property
    def full(self) -> bool:
        return self.cap is not None and self.used >= self.cap


#: 計算の見込みを数えられないときの理由（D43 §7.2 の「数えられません（記録を読めない）」）。
COSTS_UNREADABLE_RECORDS: Final = "記録を読めない"
COSTS_UNREADABLE_SETTINGS: Final = "設定を読めない"


@dataclass(frozen=True, slots=True)
class Costs:
    """計算の見込み（D43 §7.2、仮置き 28・29。成績を持たない）。

    - `shown`: 「Voyager Research Engine の計算（いま）」の箱を出すか。研究の保存先が設定にあるとき
      真。設定を読めないときは AWS を使うかどうかが分からないので、箱を出して理由を書く（真）。
    - `month`: 数える月（UTC の `YYYY-MM`。`month_of`。AWS の請求の月と同じ）。
    - `spend`: 今月の数え（`month_spend`。数えられないときは `None`）。
    - `budget`: 月の上限（`aws.monthly_budget_usd`。設定に無い・読めないときは `None`）。
    - `problem`: 数えられない理由（`COSTS_UNREADABLE_*`。数えられれば `None`）。
    - `by_card`: カード → 使った分のドル（全部の版・全部の種類・全部の月。外の仕事の記録がある
      カードだけ）。数えられないときは `None`。
    """

    shown: bool
    month: str
    spend: MonthSpend | None
    budget: float | None
    problem: str | None
    by_card: Mapping[str, float] | None

    def __post_init__(self) -> None:
        # 渡された対応表の写しを読むだけの形で持つ（frozen の中身を外から変えられないように）。
        if self.by_card is not None:
            object.__setattr__(self, "by_card", MappingProxyType(dict(self.by_card)))


@dataclass(frozen=True, slots=True)
class RunnerSummary:
    last_step: datetime
    phase: GlobalPhase
    stop_reasons: tuple[str, ...]
    aws_launch_reasons: tuple[str, ...]
    #: main の全部のテストの落ち・結果待ちで merge を控えている理由（`GlobalState.merge_hold`。
    #: 控えていなければ `None`）と、新しい計算が実行記録の PR を待っているか（D33 の決定 23）。
    merge_hold: str | None
    launch_waits_record: bool
    #: Mac で使っている枠の数（比較の基準の記録を読めず数えられなければ `None`）。
    mac_slots_used: int | None
    mac_slots_max: int
    #: AWS で稼働中の計算機の台数（外の仕事の記録を読めず数えられなければ `None`）。
    aws_machines: int | None
    aws_machines_max: int | None
    intake: tuple[Intake, ...]
    #: 枠と上限の設定を読めなかったときの 1 文（読めれば `None`）。
    settings_problem: str | None
    #: 段の比較の段の起動を止めている理由（範囲「段の起動」。D45 §22）。
    stage_launch_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Snapshot:
    """進行状況の画面の 1 回分の材料。`runner` が `None` なら Voyager Research Engine の状態が
    まだ無い。"""

    now: datetime
    runner: RunnerSummary | None
    #: 全体の状態のファイルはあるが読めない。
    runner_unreadable: bool
    running: tuple[CardRow, ...]
    stopped: tuple[CardRow, ...]
    queue: tuple[Queued, ...]
    finished: tuple[Finished, ...]
    #: 計算の見込み（D43 §7.2。実装 PR 3）。`None` は数えていない（テストで材料を手で作るとき）。
    costs: Costs | None = None
    #: 実際の請求の 2 つの箱（D43 §7.1。実装 PR 4）。`None` は読んでいない（テストで材料を
    #: 手で作るとき。そのときは 3 つ目の箱だけを出す）。
    bill: BillView | None = None

    @property
    def stale(self) -> bool:
        return self.runner is not None and self.now - self.runner.last_step > STALE_AFTER


def _symbol_of(path: Path) -> str:
    try:
        value = load_yaml_mapping(path).get("symbol")
    except (ConfigError, OSError, UnicodeDecodeError):
        return ""
    return value if isinstance(value, str) else ""


def _queue(paths: Paths) -> list[Queued]:
    if not paths.queue.is_dir():
        return []
    return [
        Queued(path.name[: -len(".yaml")], _symbol_of(path))
        for path in sorted(paths.queue.iterdir())
        if is_card_file_name(path.name) and path.is_file() and not path.is_symlink()
    ]


def _finished(paths: Paths) -> list[Finished]:
    """出来事の記録の `card_finished` の直近（新しい順）。読めない行は飛ばす。

    `outcome`（終わり方）は読まない。
    """
    if not paths.events.is_file():
        return []
    found: list[Finished] = []
    for line in paths.events.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
            if item.get("kind") != "card_finished":
                continue
            found.append(Finished(str(item["card"]), parse_time(str(item["at"]))))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    found.sort(key=lambda item: item.at, reverse=True)
    return found[:RECENT_FINISHED]


def _screened_out(card: CardState) -> bool:
    """事前スクリーニングで落ちて終わったカードか: 終わり・記録の分類が「落とす」・版 1 を実行して
    いない（決定 D46-N8）。落とす線はまだ無いので、いまは当たるカードが無い。"""
    screening = card.screening if isinstance(card.screening, Mapping) else {}
    result = screening.get("result")
    run = card.run if isinstance(card.run, Mapping) else {}
    return (
        card.phase_enum is CardPhase.C14
        and card.version == 1
        and not run.get("launched_at")
        and isinstance(result, Mapping)
        and result.get("verdict") == VERDICT_DROP
    )


def _screening_facts(card: CardState) -> tuple[datetime | None, int | None]:
    """事前スクリーニング中（CS2）のカードの起動の時刻と見積もりの秒（決定 D46-N9。読めなければ
    `None`）。"""
    if card.phase_enum is not CardPhase.CS2 or not isinstance(card.screening, Mapping):
        return None, None
    launched, estimate = card.screening.get("launched_at"), card.screening.get("estimate_seconds")
    try:
        started = parse_time(launched) if isinstance(launched, str) else None
    except ValueError:
        started = None
    known = isinstance(estimate, int) and not isinstance(estimate, bool) and estimate > 0
    return started, estimate if known else None


def _finished_detail(
    paths: Paths,
    item: Finished,
    known: Mapping[str, tuple[str, str | None]],
    places: PlaceStore,
    screened_out: Collection[str] = (),
) -> Finished:
    """最近終わったカードに通貨と計算の場所を添える（表示名と「計算の場所」の列。D43 §11.2 の P6）。

    通貨は Voyager Research Engine の状態のカード、無ければ `done/` のカードのファイルの `symbol`
    だけを読む（終わり方の記録 `*.outcome.yaml` は読まない）。場所は場所の記録（読めなければ
    `None`）。
    """
    symbol, place = known.get(item.card_id, ("", None))
    if not symbol:
        path = paths.done / f"{item.card_id}.yaml"
        if is_card_file_name(path.name) and path.is_file() and not path.is_symlink():
            symbol = _symbol_of(path)
    if place is None:
        place = _place(places, item.card_id)
    return Finished(item.card_id, item.at, symbol, place, item.card_id in screened_out)


def _mac_slots(card: CardState, place: str | None) -> int:
    """Voyager Research Engine の `_used` と同じ数え方の、カード 1 枚の Mac の枠の数。

    場所の記録を読めないカード（`place` が `None`）は、run が実行中でなくても、終わり（C14）で
    なければ枠 1 つと数える（D40 §8.7 の D2 a）。
    """
    used = 0
    run = card.run or {}
    if place != PLACE_AWS and (
        card.phase_enum in {CardPhase.C4, CardPhase.C5}
        or (run.get("launched_at") and not run.get("finished") and card.ending is not None)
    ):
        used += int(run.get("slots", 1))
    elif place is None and card.phase_enum is not CardPhase.C14:
        used += 1
    for proc in card.procs.values():
        used += int(proc.get("slots", 0) or 0)
    return used


def _place(places: PlaceStore, card_id: str) -> str | None:
    try:
        return places.place_of(card_id)
    except ToolFailure:
        return None


def _working_place(places: PlaceStore, card_id: str, *, store: bool) -> str | None:
    """いまの処理を実行する場所（Mac の枠の数えに使う。画面に出す「計算の場所」は、実行した場所の
    `_place`）。研究の保存先の設定が無くなった後は、手元に持ち帰ったカードは Mac（D71 §3.3 の 7）。
    """
    try:
        return places.working_place(card_id, store=store)
    except ToolFailure:
        return None


def _baseline_slots(store: StateStore, places: PlaceStore, *, remote: bool) -> int | None:
    """実行中の比較の基準（D45 §5.2 の表 2-B の B1）が使う Mac の枠の数。

    基準の試みはカードの並び（`state.cards`）に入らないが、Voyager Research Engine はカードと同じに
    枠を数える（`_load_baselines`・`_used`。D25 §4.4 の 2026-12-18 の注記）。記録を読めなければ
    `None`。
    """
    slots = 0
    try:
        for record in BaselineStore(store.root / "baselines").all():
            running = record.phase_enum is BaselinePhase.B1
            if running and store.card_path(record.experiment_id).is_file():
                attempt = store.load_card(record.experiment_id)
                place = _working_place(places, attempt.card_id, store=remote)
                slots += _mac_slots(attempt, place)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return slots


def _elapsed(card: CardState, seen: Seen | None, now: datetime) -> tuple[timedelta | None, bool]:
    """この段に入ってからの経過と、目安かどうか（C4 は `run.launched_at`、CS2 は事前
    スクリーニングの起動の時刻を使う。仮置き 7、決定 D46-N9）。"""
    run = card.run or {}
    launched = run.get("launched_at")
    if card.phase_enum is CardPhase.C4 and isinstance(launched, str):
        try:
            return now - parse_time(launched), False
        except ValueError:
            pass
    started, _ = _screening_facts(card)
    if started is not None:
        return now - started, False
    if seen is None:
        return None, True
    return now - parse_time(seen.since), seen.rough


def _row(card: CardState, place: str | None, seen: Seen | None, now: datetime) -> CardRow:
    elapsed, rough = _elapsed(card, seen, now)
    run = card.run or {}
    estimate = run.get("estimate_seconds") if card.phase_enum is CardPhase.C4 else None
    if card.phase_enum is CardPhase.CS2:
        estimate = _screening_facts(card)[1]
    return CardRow(
        card_id=card.card_id,
        symbol=card.symbol,
        version=card.version,
        place=place,
        phase=card.phase_enum,
        elapsed=elapsed,
        rough=rough,
        estimate_seconds=int(estimate) if isinstance(estimate, int | float) else None,
        reasons=tuple(sorted(card.reason_ids())),
        issues=tuple(sorted({item.issue for item in card.reasons if item.issue is not None})),
    )


def _unreadable_row(card_id: str, place: str | None) -> CardRow:
    return CardRow(card_id, "", 0, place, None, None, False, None, (), ())


def _compute(paths: Paths) -> tuple[ComputeSettings | None, str | None]:
    """計算機の設定（読めなければ `None` と理由の 1 文）。"""
    try:
        return load_compute(paths.compute), None
    except ToolFailure as exc:
        return None, f"計算機の設定を読めない: {exc}"


def _settings(
    paths: Paths, mouths: list[str], compute: ComputeSettings | None, compute_problem: str | None
) -> tuple[tuple[Intake, ...], int | None, str | None]:
    """取り出しの上限（口ごと）と AWS の計算機の上限。読めない設定は空にして 1 文を返す
    （片方が読めなくても、もう片方は出す）。"""
    problems: list[str] = []
    intake: tuple[Intake, ...] = ()
    machines: int | None = None
    try:
        limits = mouth_limits(DirView(paths.repo))
    except ToolFailure as exc:
        problems.append(f"始めるカードの枚数の上限の設定を読めない: {exc}")
    else:
        intake = tuple(
            Intake(planner_label(mouth), mouths.count(mouth), limits.cap(mouth), mouth)
            for mouth in MOUTHS
            if limits.cap(mouth) is not None
        )
    if compute_problem is not None:
        problems.append(compute_problem)
    elif compute is not None and compute.aws is not None:
        machines = compute.aws.max_machines
    return intake, machines, "。".join(problems) or None


def _jobs(paths: Paths) -> list[JobRecord] | None:
    """全部の外の仕事の記録（1 つでも読めなければ `None`）。1 回の作り直しで 1 度だけ読む。"""
    try:
        return JobStore(paths.cloud).all()
    except ToolFailure:
        return None


def _aws_machines(records: Sequence[JobRecord] | None) -> int | None:
    """AWS で稼働中の計算機の台数（D41 §3.2 の 3）。数えられなければ `None`。

    Voyager Research Engine が計算機の上限を判定するときと同じ数え（`plan_launch`。動いている外の
    仕事 1 つを 1 台）。最初の run だけでなく、審査・再現・報告の計算機も入る。
    """
    if records is None:
        return None
    try:
        return sum(1 for record in records if record.active)
    except TypeError:  # 状態の欄が文字でない（壊れた記録）。
        return None


def _costs(
    records: Sequence[JobRecord] | None, now: datetime, compute: ComputeSettings | None
) -> Costs:
    """計算の見込み（D43 §7.2、仮置き 28・29）。`compute` が `None` なら設定を読めない。

    今月の数えは `month_spend(全部の外の仕事の記録, month=month_of(now), now, 単価)`（月の上限の
    判定と同じ数え）。カードごとの計算費用は、そのカードの外の仕事の記録の `job_cost` の使った分の
    合計（残りの予約は足さない。仮置き 29）。読めない記録が 1 つでもあれば（`records` が
    `None`）、どちらも数えられない（どのカードの記録かが分からないため）。
    """
    month = month_of(now)
    if compute is None:
        return Costs(True, month, None, None, COSTS_UNREADABLE_SETTINGS, None)
    aws = compute.aws
    shown = aws is not None and aws.research_bucket is not None
    budget = None if aws is None else aws.monthly_budget_usd
    unreadable = Costs(shown, month, None, budget, COSTS_UNREADABLE_RECORDS, None)
    if records is None:
        return unreadable
    if aws is None:
        # AWS の設定（単価）が無い。外の仕事の記録が無ければ費用は 0、あれば数えられない。
        if records:
            return Costs(shown, month, None, None, COSTS_UNREADABLE_SETTINGS, None)
        return Costs(shown, month, None, None, None, {})
    try:
        spend = month_spend(records, month=month, now=now, prices=aws.prices)
        by_card: dict[str, float] = {}
        for record in records:
            used, _ = job_cost(record, now, aws.prices)
            by_card[record.card_id] = by_card.get(record.card_id, 0.0) + used
    except (ValueError, TypeError):  # 時刻の形が違う（`parse_time` の `ValueError`）。
        return unreadable
    return Costs(shown, month, spend, budget, None, by_card)


def collect(paths: Paths, now: datetime, book: SeenBook | None) -> tuple[Snapshot, SeenBook | None]:
    """画面の材料と、次に書く段の記録（書かないときは `None`: 全体の状態が読めないとき）。"""
    store = StateStore(paths.state)
    queue = _queue(paths)
    finished = _finished(paths)
    places = PlaceStore(paths.cloud)
    compute, compute_problem = _compute(paths)
    # 設定を読めなければ、研究の保存先があると読む（いままでの数え方のまま）。
    remote = compute is None or compute.research_bucket is not None
    jobs = _jobs(paths)
    costs = _costs(jobs, now, compute)
    bill = bill_view(load_record(paths.bill), now)
    try:
        state = store.load_global()
    except (OSError, ValueError, KeyError, TypeError):
        alone = tuple(_finished_detail(paths, item, {}, places) for item in finished)
        empty = Snapshot(now, None, True, (), (), tuple(queue), alone, costs, bill)
        return empty, None
    if state is None:
        # Voyager Research Engine の状態がまだ無い（作り直された）: 全カードの記録を消す（表 2-1）。
        alone = tuple(_finished_detail(paths, item, {}, places) for item in finished)
        empty = Snapshot(now, None, False, (), (), tuple(queue), alone, costs, bill)
        return empty, SeenBook(updated_at=format_time(now), cards={})
    loaded: list[tuple[str, CardState | None, str | None]] = []
    for card_id in state.cards:
        place = _place(places, card_id)
        try:
            read = store.load_card(card_id)
            read.phase_enum  # noqa: B018  知らない段の名前は読めない状態として扱う
            loaded.append((card_id, read, place))
        except (OSError, ValueError, KeyError, TypeError):
            loaded.append((card_id, None, place))
    observed: dict[str, tuple[int, str] | None] = {
        card_id: None if card is None else (card.version, card.phase) for card_id, card, _ in loaded
    }
    new_book = update_seen(book, observed, now)
    running: list[CardRow] = []
    stopped: list[CardRow] = []
    waiting: list[Queued] = []
    slots = 0
    mouths: list[str] = []
    known_cards: dict[str, tuple[str, str | None]] = {}
    screened_out: set[str] = set()
    for card_id, card, place in loaded:
        known_cards[card_id] = ("" if card is None else card.symbol, place)
        mouth = mouth_of_card(card_id)
        if mouth is not None:
            mouths.append(mouth)
        if card is None:
            running.append(_unreadable_row(card_id, place))
            continue
        slots += _mac_slots(card, _working_place(places, card_id, store=remote))
        phase = card.phase_enum
        if phase is CardPhase.C0:
            waiting.append(Queued(card_id, card.symbol))
        elif phase is CardPhase.C13:
            stopped.append(_row(card, place, new_book.cards.get(card_id), now))
        elif phase is not CardPhase.C14:
            running.append(_row(card, place, new_book.cards.get(card_id), now))
        elif _screened_out(card):
            screened_out.add(card_id)
    baseline_slots = _baseline_slots(store, places, remote=remote)
    intake, machines_max, problem = _settings(paths, mouths, compute, compute_problem)
    summary = RunnerSummary(
        last_step=datetime.fromtimestamp(store.global_path.stat().st_mtime, tz=now.tzinfo),
        phase=state.phase,
        stop_reasons=tuple(sorted({item.reason for item in state.stop_reasons()})),
        aws_launch_reasons=tuple(sorted({item.reason for item in state.aws_launch_reasons()})),
        merge_hold=state.merge_hold(),
        launch_waits_record=state.exec_pr is not None,
        mac_slots_used=None if baseline_slots is None else slots + baseline_slots,
        mac_slots_max=MAX_SLOTS,
        aws_machines=_aws_machines(jobs),
        aws_machines_max=machines_max,
        intake=intake,
        settings_problem=problem,
        stage_launch_reasons=tuple(sorted({item.reason for item in state.stage_launch_reasons()})),
    )
    known = {item.card_id for item in waiting}
    queue_rows = tuple(waiting + [item for item in queue if item.card_id not in known])
    finished_rows = tuple(
        _finished_detail(paths, item, known_cards, places, screened_out) for item in finished
    )
    snapshot = Snapshot(
        now,
        summary,
        False,
        tuple(running),
        tuple(stopped),
        queue_rows,
        finished_rows,
        costs,
        bill,
    )
    return snapshot, new_book


# --- 入力の指紋（表 2-3） -------------------------------------------------------


class FingerprintError(Exception):
    """入力の一部を読めず、指紋を計算できない。"""


def _files(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        return
    for directory, names, files in os.walk(root):
        names.sort()
        for name in sorted(files):
            yield Path(directory) / name


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _shared_parts(repo: Path, head: Callable[[Path], str]) -> list[Any]:
    """両方の画面に共通の部分（仮置き 14 の (3)・(4)）と、D43 §5.3 の 5 つ目の部分（Voyager Research
    Engine の状態のカードの識別子と「進行中・待ち・それ以外」の区分。一覧の行の状態が変わったら
    作り直す。状態が読めないときは `"unreadable"` の印。`card_states.fingerprint_part`）。
    読めなければ `OSError`・`ToolFailure`。"""
    parts: list[Any] = []
    for relative in ("research/hypotheses", "runs/runner/figures"):
        base = repo / relative
        parts.append([[path.relative_to(base).as_posix(), _sha256(path)] for path in _files(base)])
    parts.append(head(repo))
    parts.append(runner_card_classes(Paths(repo).state))
    return parts


def _digest(parts: list[Any]) -> str:
    text = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fingerprint_local(repo: Path, head: Callable[[Path], str]) -> str:
    """手元の画面の入力の指紋（仮置き 14 の (1)・(3)・(4)。(2) の写しの取ってきた時刻は写しの画面
    だけのもの。`fingerprint_store`）。

    (1) `runs/experiments/` の下のファイルの名前と更新時刻、(3) `research/hypotheses/` と
    `runs/runner/figures/` の下のファイルの名前と SHA-256、(4) メインの worktree の HEAD の
    コミット、(5) Voyager Research Engine の状態のカードの区分（D43 §5.3。
    `_shared_parts`）。加えて、上の帯のリンクの行き先のページがあるかどうか: 進行状況の画面
    （`runs/viewer/progress.html`。最初の 1 回は進行状況の画面より先に作り直すので、次の回で
    作り直してリンクを入れる）と、写しの画面（`runs/viewer_store/runs/viewer/index.html`。写しの
    画面ができたら、手元の画面と詳しい説明のページの上の帯の「戦略と結果」は写しの画面を指す。
    D41 §6、D43 §3.1）。読めない入力があれば `FingerprintError`。
    """
    paths = Paths(repo)
    parts: list[Any] = []
    try:
        experiments = repo / "runs" / "experiments"
        parts.append(
            [
                [path.relative_to(experiments).as_posix(), path.stat().st_mtime_ns]
                for path in _files(experiments)
            ]
        )
        parts.extend(_shared_parts(repo, head))
        parts.append(paths.page.is_file())
        parts.append((paths.store_viewer / SCREEN_PAGE).is_file())
    except (OSError, ToolFailure) as exc:
        raise FingerprintError(str(exc)) from exc
    return _digest(parts)


def store_root(repo: Path) -> Path | None:
    """作業用の写しのルートディレクトリ（設定に研究の保存先と写しのルートディレクトリがあるときだけ。
    無ければ `None`: 写しの画面は作らない。表 2-3 の「写しの根が設定に無い」）。設定を読めなければ
    `FingerprintError`。"""
    try:
        settings = load_compute(repo / "configs" / "runner" / "compute.yaml")
    except ToolFailure as exc:
        raise FingerprintError(f"計算機の設定を読めない: {exc}") from exc
    aws = settings.aws
    if aws is None or aws.research_bucket is None:
        return None
    return aws.workcopy_root


def fingerprint_store(repo: Path, root: Path, head: Callable[[Path], str]) -> str:
    """写しの画面の入力の指紋（仮置き 14 の (2)・(3)・(4)、仮置き 23）。

    (2) 作業用の写しを取ってきた時刻（写しのルートディレクトリの記録。写しの中身は開かない）、
    (3)・(4)・(5) は手元の画面と同じ。加えて、写しのルートディレクトリの場所と、上の帯のリンクの
    行き先のページ（進行状況の画面）があるかどうか。写しの画面の上の帯は手元の画面を
    指さない（D41 §6、実装 PR 6）ので、手元の研究の画面があるかどうかは入れない。取ってきた
    時刻が無い（まだ取ってきていない・記録が読めない）ときや、読めない入力があれば
    `FingerprintError`。
    """
    paths = Paths(repo)
    fetched = fetched_at(root)
    if fetched is None:
        raise FingerprintError(f"作業用の写しの取ってきた時刻を読めない（{root}）")
    parts: list[Any] = [str(root), fetched]
    try:
        parts.extend(_shared_parts(repo, head))
        parts.append(paths.page.is_file())
    except (OSError, ToolFailure) as exc:
        raise FingerprintError(str(exc)) from exc
    return _digest(parts)


def load_fingerprint(path: Path) -> str | None:
    """記録した指紋（無い・読めない・壊れているときは `None`: 表 2-3 の「記録が無い」）。"""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))["fingerprint"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return value if isinstance(value, str) else None


def save_fingerprint(path: Path, value: str, now: datetime) -> None:
    write_json(path, {"fingerprint": value, "at": format_time(now)})
