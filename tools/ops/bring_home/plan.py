"""退避の写しのどの物を `data/` と `runs/` に戻すか（D71 §3.3 の 5、仮決定 6・50・51・52）。

- `data/` の下: 手元に無い物を全部戻す。git で管理するファイル（snapshot の目録など）も SHA-256 を
  比べるが、手元に無いときは S3 の写しを置かずに止まる（git が正本。checkout で戻す）。
- 版のディレクトリ: 正本が S3 のカード（AWS のカードと、正本を S3 に切り替えた Mac のカード）の
  全部。ほかの実験は、手元に版のディレクトリが無い物だけ（あれば手元が正本）。
- 再現の照合の報告と、一致と記録されていない再現の出力: 版のディレクトリと同じ分け方で戻す。
- run の詳細（`runs/<run_id>/`）: 残すと決まった種類（D70-1 = A）だけ。候補のカード・比較の基準・
  一巡の記録が main に入っていないカード・失敗した版。**どの版が使ったか分からない物は戻す**。
- `jobs/`・`migration/`・比較の基準の共有の写し・作り直せる画面（`runs/viewer/` など）・Voyager
  Research Engine の状態: 戻さない（退避の写しに残る）。
- `runs/` の下のほかの物: 戻す（見分けられない物は、戻す側に倒す）。

戻す物と同じ名前の物が手元にあれば SHA-256 を比べ、同じなら何もせず、違えば食い違いとして返す
（呼び手は 1 つも置かずに止まる）。中身は開かない。run の識別子だけは、評価の口（`run_ids`）が探索の
記録の表の 1 列から読む（成績の列は読まない）。
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from odyssey_fx.marketdata.domain.access import AccessClass
from tools.ops.bring_home.stash import BUCKET_DIR, Digests, Listing
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.cloud_tidy import is_repro_copy
from tools.ops.research_runner.disk import has_search_record, is_run_id
from tools.ops.research_runner.finished import recorded_in, settled, tidy_target
from tools.ops.research_runner.ports import RunIdsUnreadable
from tools.ops.research_runner.state import CardState
from tools.ops.research_runner.store import version_prefix

__all__ = ["Action", "Plan", "RunOwners", "build_plan", "released_versions", "run_owners"]

_VERSION_OBJECT: Final = re.compile(r"runs/(experiments|reproductions)/([^/]+)/v([1-9][0-9]*)/(.+)")
#: `runs/` の直下で、戻さない物（作り直せる画面・Voyager Research Engine の状態・共有の写し）。
_LEFT_IN_RUNS: Final = frozenset({"viewer", "viewer_store", "runner", "shared-baselines"})
#: 封印の区分の名前（`data/` の下にあってはならない物。見つけたら置かずに止める）。
_SEALED_NAMES: Final = frozenset(
    item.value for item in AccessClass if item is not AccessClass.RESEARCH_HISTORY
)
#: 完成の印（まとまりの最後に置く。途中で止まった run の詳細を「完成している」と読ませない）。
_MARKS: Final = ("evaluation.json", "manifest.json")


@dataclass(frozen=True, slots=True)
class Action:
    """手元に置く物 1 つ（名前は S3 でも手元でも同じ）。"""

    key: str
    size: int


@dataclass(slots=True)
class Plan:
    #: 置く物（置く順）。
    place: list[Action] = field(default_factory=list)
    #: もう手元にある（SHA-256 が同じ）物の数。
    present: int = 0
    #: 手元の同じ名前の物と中身が違う・置けない場所にある（1 つでもあれば、何も置かない）。
    conflicts: list[str] = field(default_factory=list)
    #: 戻さない物の数（理由 → 件数）。
    left: dict[str, int] = field(default_factory=dict)
    #: 一覧にある版のディレクトリ（実験 → 版のディレクトリの名前）。
    version_dirs: dict[str, set[str]] = field(default_factory=dict)
    #: 手元に無かったので戻す、正本が S3 のカードでない実験のフォルダ（版のディレクトリと再現の
    #: 出力）。途中で止まると手元に一部だけができるので、次の実行に渡す（`started`）。
    restoring: set[str] = field(default_factory=set)

    @property
    def bytes(self) -> int:
        return sum(action.size for action in self.place)


@dataclass(frozen=True, slots=True)
class RunOwners:
    """run の詳細を、残すと決まった種類と、消してよい種類に分けた結果。"""

    #: 消してよい版だけが使う run の識別子（これだけを戻さない）。
    released: frozenset[str]
    #: 探索の記録を読めない版（1 つでもあれば `released` は空）。
    unreadable: tuple[str, ...]


def released_versions(
    cards: Iterable[CardState],
    done_files: Collection[str] | None,
    review_ledger: Callable[[], bytes | None],
) -> set[tuple[str, int]]:
    """出力を消してよい版（実験・版）。規則は Voyager Research Engine の片づけと同じ（D70 §3.1。
    `finished.py`）: 候補でない終わりで、未解除の理由と待っている PR が無く、一巡の記録が main に
    入ったカード。`done_files`（main の `done/` の一覧）を読めなければ空（全部残す）。同じ実験を
    2 枚のカードが持てば、両方が当たるときだけ。"""
    owners: dict[tuple[str, int], bool] = {}
    for card in cards:
        if not card.experiment:
            continue
        free = (
            done_files is not None
            and settled(card)
            and tidy_target(card, review_ledger) is True
            and recorded_in(done_files, card.card_id)
        )
        for version in range(1, card.version + 1):
            key = (card.experiment, version)
            owners[key] = owners.get(key, True) and free
    return {key for key, free in owners.items() if free}


def run_owners(
    roots: Sequence[Path],
    released: Collection[tuple[str, int]],
    run_ids: Callable[[Path], tuple[str, ...]],
) -> RunOwners:
    """`roots`（退避の写しと手元）の版のディレクトリの探索の記録から、戻さない run を決める。

    残す版がどれか 1 つでも使う run は戻す。探索の記録を読めない版が 1 つでもあれば、共有を
    確かめられないので、全部の run を戻す（戻す側に倒す）。
    """
    free: set[str] = set()
    kept: set[str] = set()
    unreadable: list[str] = []
    for root in roots:
        for path in sorted((root / "runs" / "experiments").glob("*/v*")):
            number = re.fullmatch(r"v([1-9][0-9]*)", path.name)
            if number is None or not path.is_dir():
                continue
            try:
                ids = run_ids(path) if has_search_record(path) else ()
            except (RunIdsUnreadable, OSError):
                unreadable.append(path.relative_to(root).as_posix())
                continue
            key = (path.parent.name, int(number.group(1)))
            (free if key in released else kept).update(ids)
    gone = frozenset() if unreadable else frozenset(free - kept)
    return RunOwners(gone, tuple(unreadable))


def build_plan(
    repo: Path,
    stash: Path,
    listing: Listing,
    *,
    tracked: Collection[str],
    s3_experiments: Collection[str],
    repro_matched: Mapping[str, bool],
    started: Collection[str],
    owners: RunOwners,
    digests: Digests,
) -> Plan:
    """一覧の物ごとに、置く・もうある・食い違う・戻さない、を決める（何も書かない）。

    `s3_experiments` は正本が S3 のカードと比較の基準の実験の名前。`repro_matched` はカードの実験 →
    再現が「一致」と記録されたか（記録の無い実験は、再現の出力を全部戻す）。`started` は、前の
    実行が戻し始めたフォルダ（手元にあっても、手元が正本とは読まずに続きを戻す）。
    """
    plan = Plan()
    local_dirs: dict[str, bool] = {}

    def has_local(prefix: str) -> bool:
        if prefix not in local_dirs:
            local_dirs[prefix] = os.path.lexists(repo / prefix)
        return local_dirs[prefix]

    def left_reason(key: str) -> str | None:
        top, _, rest = key.partition("/")
        if top == "data":
            return None
        if top != "runs":
            return f"{top}/（研究の流れは読まない）"
        found = _VERSION_OBJECT.fullmatch(key)
        if found is not None:
            kind, experiment, version, name = found.groups()
            if kind == "experiments":
                plan.version_dirs.setdefault(experiment, set()).add(
                    version_prefix(experiment, int(version))
                )
            folder = f"runs/{kind}/{experiment}/v{version}"
            if experiment not in s3_experiments:
                if has_local(folder) and folder not in started:
                    return "手元が正本の実験"
                plan.restoring.add(folder)
            if (
                kind == "reproductions"
                and is_repro_copy(name)
                and repro_matched.get(experiment, False)
            ):
                return "再現が一致した出力の写し"
            return None
        side = rest.partition("/")[0]
        if side in _LEFT_IN_RUNS:
            return f"runs/{side}/（戻さない決まり）"
        if is_run_id(side) and side in owners.released:
            return "消してよいと決まった run の詳細（D70-1）"
        return None

    for key, size in sorted(listing.objects.items()):
        reason = left_reason(key)
        if reason is not None:
            plan.left[reason] = plan.left.get(reason, 0) + 1
            continue
        if key.startswith("data/") and _looks_sealed(key):
            plan.conflicts.append(f"封印の区分の名前の物が data/ にある（置かない）: {key}")
            continue
        problem = _blocked(repo, key)
        if problem is not None:
            plan.conflicts.append(problem)
        elif not os.path.lexists(repo / key):
            if key in tracked:
                plan.conflicts.append(f"git で管理するファイルが手元に無い（git で戻す）: {key}")
            else:
                plan.place.append(Action(key, size))
        elif (repo / key).stat().st_size == size and digests.of(repo / key) == digests.of(
            stash / BUCKET_DIR / key
        ):
            plan.present += 1
        else:
            plan.conflicts.append(f"手元の同じ名前の物と中身が違う: {key}")
    plan.place.sort(key=lambda action: (_rank(action.key), action.key))
    return plan


def _looks_sealed(key: str) -> bool:
    return any(part in _SEALED_NAMES or "sealed" in part.casefold() for part in key.split("/"))


def _rank(key: str) -> int:
    name = key.rsplit("/", 1)[-1]
    return _MARKS.index(name) + 1 if name in _MARKS else 0


def _blocked(repo: Path, key: str) -> str | None:
    """置く場所の途中がリンクかファイル・同じ名前の物が普通のファイルでないときの文。"""
    path = repo
    parts = key.split("/")
    for index, part in enumerate(parts):
        path = path / part
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ToolFailure(f"{path} を確かめられない: {type(exc).__name__}") from exc
        last = index == len(parts) - 1
        if not (stat.S_ISREG(mode) if last else stat.S_ISDIR(mode)):
            return (
                f"置く場所がリンクか、別の種類の物になっている: {path.relative_to(repo)}（{key}）"
            )
    return None
