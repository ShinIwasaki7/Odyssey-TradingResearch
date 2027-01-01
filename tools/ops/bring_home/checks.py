"""持ち帰りの検査（D71 §3.3 の 1・5・7）。読むだけで、何も書かない。

- `engine_problems`: 始めてよいか（Voyager Research Engine が全体の停止中・カードと比較の基準の
  切れ目・外の仕事が残っていない）。
- `data_problems`: 研究期間の入力データが手元に全部あるか（git で管理する snapshot の目録が指す
  ファイルと、設定が指すスワップの値の版・幅の表の版）。
- `remaining_problems`: 持ち帰っていないカードが残っていないか。計算の場所の PR（`place: mac` にし、
  `aws` の項目を消す PR）を merge する前に使う。
- `lost_versions`: 正本が研究の保存先のカードの、実行した版のディレクトリが欠けていないか（欠けた
  まま設定を切り替えると、台帳の照合からその版が知らせずに外れる。D71 §3.4）。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.domain.access import AccessClass
from tools.cloud.spread_transfer import local_table_problem
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.baseline_state import BaselinePhase, BaselineStore
from tools.ops.research_runner.cloud import JobStore
from tools.ops.research_runner.compute import PlaceStore
from tools.ops.research_runner.ledger_rows import executed_versions
from tools.ops.research_runner.repro import swap_table_missing
from tools.ops.research_runner.state import (
    CardPhase,
    CardState,
    GlobalPhase,
    GlobalState,
    StateStore,
)
from tools.ops.research_runner.store import version_prefix

__all__ = [
    "CONFIG_DIRS",
    "Engine",
    "data_problems",
    "engine_problems",
    "load_engine",
    "lost_versions",
    "remaining_problems",
]

#: 入力データの版を指す設定の場所。
CONFIG_DIRS: Final = ("configs/experiments", "configs/policies/research")
_SNAPSHOTS: Final = "data/snapshots"


@dataclass(frozen=True, slots=True)
class Engine:
    """Voyager Research Engine の状態のうち、持ち帰りが読む物（成績は入っていない）。"""

    state: GlobalState
    #: カードと、比較の基準の試みの状態（識別子 → 状態）。
    cards: dict[str, CardState]
    #: 比較の基準の段（実験の識別子 → 段）。
    baselines: dict[str, BaselinePhase]
    places: PlaceStore
    jobs: JobStore

    def known_ids(self) -> list[str]:
        """場所の記録があるか、状態にあるカードと比較の基準の識別子。"""
        recorded = {path.stem for path in (self.places.root / "places").glob("*.json")}
        return sorted(recorded | set(self.cards) | set(self.baselines))

    def store_ids(self) -> list[str]:
        """正本が研究の保存先にあるカードと比較の基準（読めない場所の記録は `ToolFailure`）。"""
        return [item for item in self.known_ids() if self.places.on_research_store(item)]

    def experiment_of(self, card_id: str) -> str | None:
        """カードの実験の名前（比較の基準は識別子が実験の名前。無ければ `None`）。"""
        card = self.cards.get(card_id)
        if card is not None and card.experiment:
            return card.experiment
        return card_id if card_id in self.baselines else None


def load_engine(repo: Path) -> Engine:
    """状態を読む（無い・読めなければ `ToolFailure`）。"""
    root = repo / "runs" / "runner" / "state"
    store = StateStore(root)
    try:
        state = store.load_global()
        if state is None:
            raise ToolFailure(
                f"Voyager Research Engine の状態が無い: {store.global_path}（ふだんのフォルダで"
                "実行するか、--repo で指定する）"
            )
        cards = {card_id: store.load_card(card_id) for card_id in state.cards}
        baselines = {
            record.experiment_id: record.phase_enum
            for record in BaselineStore(root / "baselines").all()
        }
        for name in baselines:
            if store.card_path(name).is_file():
                cards[name] = store.load_card(name)
    except (OSError, ValueError, LookupError, TypeError, AttributeError) as exc:
        raise ToolFailure(
            f"Voyager Research Engine の状態を読めない: {type(exc).__name__}: {exc}"
        ) from exc
    return Engine(state, cards, baselines, PlaceStore(root / "cloud"), JobStore(root / "cloud"))


def engine_problems(engine: Engine) -> list[str]:
    """始められない理由（空なら始めてよい）。1 歩が実行中かどうかは、呼び手がロックで見る。"""
    problems: list[str] = []
    if engine.state.phase is not GlobalPhase.G1:
        problems.append("Voyager Research Engine が全体の停止中でない（人間が止めてから始める）")
    for card_id in engine.store_ids():
        card, baseline = engine.cards.get(card_id), engine.baselines.get(card_id)
        if baseline is BaselinePhase.B1:
            problems.append(f"{card_id}: 比較の基準を作っている途中")
        elif baseline is None and card is not None and card.phase != CardPhase.C14.name:
            problems.append(f"{card_id}: カードが終わりの段（C14）でない（{card.phase}）")
    problems += [
        f"{record.card_id}: AWS の計算機の仕事 {record.job_id} が終わっていない（{record.state}）"
        for record in engine.jobs.all()
        if record.active
    ]
    return problems


def stale_jobs(engine: Engine, card_id: str, since: str) -> list[str]:
    """`since` より後に起こした（か終わった）、そのカードの AWS の計算機の仕事。"""
    return [
        record.job_id
        for record in engine.jobs.of_card(card_id)
        if max(record.created_at, record.launched_at or "", record.ended_at or "") > since
    ]


def remaining_problems(repo: Path, engine: Engine) -> list[str]:
    """持ち帰っていないカードと、持ち帰りの後に手元が古くなったか、欠けたカード。"""
    problems: list[str] = []
    for card_id in engine.known_ids():
        try:
            if not engine.places.on_research_store(card_id):
                continue
            home = engine.places.brought_home(card_id)
        except ToolFailure as exc:
            problems.append(f"{card_id}: 場所の記録を読めない: {exc}")
            continue
        if home is None:
            problems.append(f"{card_id}: 正本が研究の保存先（S3）にあり、まだ持ち帰っていない")
            continue
        problems += [
            f"{card_id}: 持ち帰ったはずの {name} が手元に無い"
            for name in home.version_dirs
            if not (repo / name).is_dir()
        ]
        problems += [
            f"{card_id}: 持ち帰り（{home.at}）の後に AWS で実行された（{job}）。持ち帰り直す"
            for job in stale_jobs(engine, card_id, home.at)
        ]
    return problems


def lost_versions(
    repo: Path, engine: Engine, ledgers: Iterable[bytes], listed: Collection[str] | None = None
) -> list[str]:
    """正本が研究の保存先のカードと比較の基準の、実行した版のうち、版のディレクトリが `listed`
    （バケットの一覧にある版のディレクトリの名前）にも手元にも無い物。`listed` を渡さなければ、
    手元だけを見る。

    実行した版は、カードの状態の実行の記録（`executions`）か、試行台帳（`ledgers`。実験の名前と版の
    有無だけを見る）の行がある版。どちらにも無い版（事前登録だけの版など）は数えない。台帳が無い・
    読めない行がある・カードの状態が無いときは、確かめられないので、その文を返す。
    """
    tables = list(ledgers)
    if not tables:
        return ["試行台帳を読めないので、実行した版がそろっているかを確かめられない"]
    where = "手元に無い" if listed is None else "S3 の一覧にも手元にも無い"
    problems: list[str] = []
    rows: set[tuple[str, int]] = set()
    for data in tables:
        found, broken = executed_versions(data)
        rows |= found
        if broken:
            problems.append(
                f"試行台帳に読めない行が {broken} 行あり、実行した版がそろっているかを"
                "確かめられない"
            )
    for card_id in engine.store_ids():
        experiment, card = engine.experiment_of(card_id), engine.cards.get(card_id)
        if experiment is None:
            if card is None:
                problems.append(f"{card_id}: カードの状態が無く、実行した版を確かめられない")
            continue
        versions = {version for name, version in rows if name == experiment}
        try:
            versions |= {int(key) for key in (card.executions if card is not None else {})}
        except (TypeError, ValueError):
            problems.append(f"{card_id}: カードの状態の実行の記録の形が違う")
        problems += [
            f"{card_id}: 実行した版のディレクトリが、{where}: {name}"
            for version in sorted(versions)
            if (name := version_prefix(experiment, version)) not in (listed or ())
            and not (repo / name).is_dir()
        ]
    return problems


# --- 入力データ ---------------------------------------------------------------------------


def _pinned(value: Any, key: str) -> Iterator[Any]:
    """設定の中の、項目 `key`（スワップの値か幅の表の版）の中身を全部返す。"""
    if isinstance(value, dict):
        for name, item in value.items():
            if name == key and item is not None:
                yield item
            else:
                yield from _pinned(item, key)
    elif isinstance(value, list):
        for item in value:
            yield from _pinned(item, key)


def _pinned_versions(repo: Path) -> tuple[dict[str, set[str]], list[str]]:
    """設定が指すスワップの値の版と幅の表の版と、読めない設定の文。"""
    found: dict[str, set[str]] = {"swap_table": set(), "spread_table": set()}
    problems: list[str] = []
    for folder in CONFIG_DIRS:
        for path in sorted((repo / folder).rglob("*.yaml")):
            name = path.relative_to(repo).as_posix()
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
                problems.append(f"設定を読めない: {name}（{type(exc).__name__}）")
                continue
            for key, versions in found.items():
                for item in _pinned(data, key):
                    version = item.get("version_id") if isinstance(item, dict) else None
                    if isinstance(version, str):
                        versions.add(version)
                    else:
                        problems.append(f"設定の {key} に版の識別子が無い: {name}")
    return found, problems


def data_problems(repo: Path, tracked: Collection[str]) -> list[str]:
    """手元に足りない、研究期間の入力データ（空なら全部ある）。ファイルの有無だけを見る（幅の表は
    SHA-256 も数える）。値は開かない。"""
    problems: list[str] = []
    store = ParquetSnapshotStore(repo / _SNAPSHOTS)
    manifests = sorted(
        path for path in tracked if path.startswith(f"{_SNAPSHOTS}/") and path.count("/") == 3
    )
    for path in manifests:
        name, _, file = path.removeprefix(f"{_SNAPSHOTS}/").partition("/")
        if file != "manifest.json":
            continue
        try:
            manifest = store.read_manifest(name)
        except (OSError, ValueError, KeyError, TypeError, KernelValueError) as exc:
            problems.append(f"snapshot の目録を読めない: {path}（{type(exc).__name__}）")
            continue
        problems += [
            f"snapshot {name} の研究期間のファイルが無い: {record.partition_id.directory}"
            for record in manifest.partitions
            if record.access_class is AccessClass.RESEARCH_HISTORY
            and not store.partition_file(name, record.partition_id).is_file()
        ]
    pinned, unread = _pinned_versions(repo)
    problems += unread
    for version in sorted(pinned["swap_table"]):
        folder = repo / "data" / "swap_tables" / version
        names = [item.name for item in folder.iterdir()] if folder.is_dir() else []
        if swap_table_missing(names):
            problems.append(f"スワップの値の版 {version} が手元に無い")
    for version in sorted(pinned["spread_table"]):
        problem = local_table_problem(repo / "data" / "spread_tables" / version)
        if problem is not None:
            problems.append(f"幅の表の版 {version}: {problem}")
    return problems
