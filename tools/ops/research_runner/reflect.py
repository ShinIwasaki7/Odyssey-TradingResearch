"""版のディレクトリの反映の規則（D37 §5.3.3、仮置き 52）。

1 つの版のディレクトリに同時に書くのは 1 者（計算機の仕事か、Mac の Voyager Research Engine）。
書き手は:

1. **記録**（`Baseline`）: 作業用の写しを取ってきた時点の正本の一覧（物の名前・ETag・SHA-256）。
2. **反映の計画**（`ReflectPlan`）: 物ごとの「書く（新しい SHA-256）・消す」の並び。完成の印に
   なる記録（束縛の記録・結末記録・終了の印）は最後。退避の世代の付け替えは「新しい名前に書いて
   から古い名前を消す」（書く → 消す → 完成の印の順に並べる）。計画は反映の前にファイルに書く
   （計算機の係は `jobs/<id>/reflect_plan.json`、Mac の Voyager Research Engine は
   `runs/runner/state/cloud/` の中）。
3. **反映**（`apply_plan`）: 反映の前とやり直しのときに正本の一覧を読み、物ごとに「控えのまま」か
   「計画の操作を済ませた姿」のどちらかなら続ける（済んだ操作は飛ばす）。どちらでもない物が 1 つ
   でもあれば何も書かずに `VersionDirConflict`（Voyager Research Engine はカードを
   `VERSION_DIR_CONFLICT` で止め、停止に残す。D37 §5.6）。
4. 計算機が反映の途中で消えたとき、Voyager Research Engine は計算機の係の計画（書式が違うので
   `agent_plan` で読み替える）と正本を `plan_progress` で照らす（すべて済み・手つかず・途中・
   食い違い）。すべて済みなら反映し終わり、ほかは正本を変えずに `VERSION_DIR_CONFLICT`
   （D37 §5.3.3 の最後と 2027-01-01 の注記）。

この部品は Voyager Research Engine の状態に依存せず、macOS の前提を入れない（計算機の係からも
呼べる。D37 §11 の 1）。読むのは物の名前と識別だけで、中身は書くために写すだけ（開いて解釈しない）。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Final

from tools.ops.research_runner.store import ObjectInfo, VersionDir, check_key, sha256_hex

__all__ = [
    "COMPLETION_NAMES",
    "NEVER_REFLECTED",
    "Baseline",
    "PlanProgress",
    "ReflectPlan",
    "ReflectResult",
    "Step",
    "VersionDirConflict",
    "agent_plan",
    "apply_plan",
    "baseline_of",
    "local_files",
    "plan_files",
    "plan_from_working_copy",
    "plan_progress",
    "reflect_files",
    "reflect_moves",
    "resumable_moves",
]

#: 完成の印になる記録（物の名前の最後の部分）。計画の最後に、この順で書く（読み手は印が見えたら
#: 中身がそろっていると読むため。D37 §5.3.3）。束縛の記録 → 結末記録 → 終了の時刻 → 終了コード。
COMPLETION_NAMES: Final = (
    "ledger_execution.json",
    "experiment_outcome.json",
    "finished_at_utc.txt",
    "exit_code.txt",
)
#: 正本に反映しない物（`console.log` は判定が出うるので上げない。D37 §5.2 の手順 7）。
NEVER_REFLECTED: Final = frozenset({"console.log"})
#: 物を別の名前へ移すとき（再実行の退避）に、元を最後に消す物の順。起動の印 → 完成の印
#: （決まった順。終了コードが最後）。途中で止まっても、元の場所に終了コードが残る間は「同じ終了
#: コードで終わった run」と読まれ、同じ判断（再実行の退避）がもう一度当たって計画の続きを行う
#: （読み手が「起動したが終了コードが無い = プロセスが消えた」と取り違えない。D37 §5.3.6）。
MOVE_LAST: Final = ("launch.json", *COMPLETION_NAMES)
#: 計画の書式の版。
PLAN_SCHEMA: Final = 1


class VersionDirConflict(Exception):
    """正本が記録のままでも計画を済ませた姿でもない（書き手が 1 者の規則が崩れた疑い）。

    `keys` は食い違った物の名前（版のディレクトリからの相対）。成績は含まない。
    """

    def __init__(self, keys: Iterable[str], detail: str = "") -> None:
        self.keys = tuple(sorted(keys))
        shown = ", ".join(self.keys[:5]) + (" ほか" if len(self.keys) > 5 else "")
        super().__init__(f"版のディレクトリの食い違い（{shown}）{detail}")


@dataclass(frozen=True, slots=True)
class Baseline:
    """記録: 取ってきた時点の正本の一覧（名前 → (ETag, SHA-256)）。

    渡された辞書は作るときに複製して読み取り専用にする（計画を作った後に呼び手の辞書が変わっても、
    比べる基準が変わらない）。
    """

    objects: Mapping[str, tuple[str, str | None]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "objects", MappingProxyType(dict(self.objects)))

    def etag(self, key: str) -> str | None:
        found = self.objects.get(key)
        return None if found is None else found[0]

    def sha256(self, key: str) -> str | None:
        found = self.objects.get(key)
        return None if found is None else found[1]

    def digest(self) -> str:
        """一覧のダイジェスト（名前と ETag の並び。仕事の書式に入れる値。D37 §5.1 の 4）。"""
        lines = "".join(f"{key}\t{self.objects[key][0]}\n" for key in sorted(self.objects))
        return sha256_hex(lines.encode("utf-8"))

    def to_json(self) -> dict[str, Any]:
        return {
            key: {"etag": etag, "sha256": digest}
            for key, (etag, digest) in sorted(self.objects.items())
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Baseline:
        return cls(
            {
                str(key): (
                    str(item["etag"]),
                    None if item.get("sha256") is None else str(item["sha256"]),
                )
                for key, item in data.items()
            }
        )


def baseline_of(infos: Iterable[ObjectInfo]) -> Baseline:
    return Baseline({info.key: (info.etag, info.sha256) for info in infos})


@dataclass(frozen=True, slots=True)
class Step:
    """計画の操作 1 つ（`put` は書く、`delete` は消す）。`key` は版のディレクトリからの相対。"""

    op: str
    key: str
    sha256: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"op": self.op, "key": self.key, "sha256": self.sha256}


@dataclass(frozen=True, slots=True)
class ReflectPlan:
    """反映の計画（記録と、順に並べた操作）。"""

    prefix: str
    baseline: Baseline
    steps: tuple[Step, ...]

    def to_bytes(self) -> bytes:
        document = {
            "schema_version": PLAN_SCHEMA,
            "prefix": self.prefix,
            "baseline": self.baseline.to_json(),
            "steps": [step.to_json() for step in self.steps],
        }
        return (json.dumps(document, ensure_ascii=False, indent=1) + "\n").encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes) -> ReflectPlan:
        document = json.loads(data.decode("utf-8"))
        if not isinstance(document, dict) or document.get("schema_version") != PLAN_SCHEMA:
            raise ValueError("反映の計画の書式が違う")
        steps = []
        for item in document["steps"]:
            op = str(item["op"])
            if op not in {"put", "delete"}:
                raise ValueError(f"反映の計画の操作が違う: {op}")
            digest = item.get("sha256")
            steps.append(
                Step(op, check_key(str(item["key"])), None if digest is None else str(digest))
            )
        return cls(
            prefix=str(document["prefix"]),
            baseline=Baseline.from_json(document["baseline"]),
            steps=tuple(steps),
        )

    def write(self, path: Path) -> None:
        """計画をファイルに書く（反映の前。名前の付け替えで書きかけを残さない）。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.tmp"
        tmp.write_bytes(self.to_bytes())
        os.replace(tmp, path)


def agent_plan(data: bytes) -> tuple[ReflectPlan, Mapping[str, Any] | None]:
    """計算機の係が書いた反映の計画（`jobs/<id>/reflect_plan.json`。`tools/cloud/compute_agent/
    reflect.py` の書式）と、反映が済んだときの結果（`result`。無い古い計画は `None`）を読む。

    読めない・書式が違えば `ValueError`。
    """
    try:
        document = json.loads(data.decode("utf-8"))
        steps = tuple(
            Step(str(op["action"]), check_key(str(op["name"])), op["sha256"])
            for op in document["ops"]
        )
        plan = ReflectPlan(
            prefix=str(document["remote_prefix"]).removesuffix("/"),
            baseline=Baseline.from_json(document["baseline"]),
            steps=steps,
        )
        result = document.get("result")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"計算機の係の反映の計画の書式が違う: {exc!r}") from exc
    for step in steps:
        if step.op not in {"put", "delete"} or (step.op == "put") != isinstance(step.sha256, str):
            raise ValueError(f"計算機の係の反映の計画の操作が違う: {step.op} {step.key}")
    return plan, result if isinstance(result, dict) else None


def _completion_rank(key: str) -> int | None:
    name = PurePosixPath(key).name
    return COMPLETION_NAMES.index(name) if name in COMPLETION_NAMES else None


def _ordered(puts: Mapping[str, str], deletes: Iterable[str]) -> tuple[Step, ...]:
    """書く（完成の印でないもの）→ 消す（完成の印でないもの）→ 完成の印を書く（決まった順）
    → 完成の印を消す（逆の順）。

    完成の印を消すのは、すべての書く操作の後に置く。再実行の退避で `search/` が
    `search.1/` へ移るとき、退避先の束縛の記録などを書いてから元の印を消すため（D37 §5.3.3 の
    「新しい名前に写してから古い名前を消す」。途中で止まっても元の記録を失わない）。
    """
    plain = [
        Step("put", key, digest)
        for key, digest in sorted(puts.items())
        if _completion_rank(key) is None
    ]
    marks = sorted(
        ((rank, key) for key in puts if (rank := _completion_rank(key)) is not None),
    )
    removed = sorted(deletes)
    plain_removed = [Step("delete", key) for key in removed if _completion_rank(key) is None]
    marks_removed = sorted(
        ((rank, key) for key in removed if (rank := _completion_rank(key)) is not None),
        key=lambda item: (-item[0], item[1]),
    )
    return (
        *plain,
        *plain_removed,
        *(Step("put", key, puts[key]) for _, key in marks),
        *(Step("delete", key) for _, key in marks_removed),
    )


def _reflected(key: str) -> bool:
    return PurePosixPath(key).name not in NEVER_REFLECTED


def local_files(working: Path) -> dict[str, str]:
    """作業用の写しのファイルの一覧（名前 → SHA-256。リンクは飛ばす）。"""
    found: dict[str, str] = {}
    for current, dirs, files in os.walk(working, followlinks=False):
        dirs[:] = [name for name in dirs if not os.path.islink(Path(current) / name)]
        for name in files:
            path = Path(current) / name
            if os.path.islink(path) or not path.is_file():
                continue
            key = path.relative_to(working).as_posix()
            found[key] = sha256_hex(path.read_bytes())
    return found


def plan_from_working_copy(
    prefix: str,
    baseline: Baseline,
    working: Path,
    *,
    exclude: Callable[[str], bool] | None = None,
) -> ReflectPlan:
    """作業用の写しと記録を比べて計画を作る（足した・変えた物を書き、無くなった物を消す）。

    `console.log` は書きも消しもしない。`exclude` が真を返す名前（作業用の写しにだけ置いたツールの
    ファイルなど）も同じ。記録の SHA-256 が分からない物は、中身が変わったものとして書く。
    """

    def kept(key: str) -> bool:
        return _reflected(key) and not (exclude is not None and exclude(key))

    current = {key: digest for key, digest in local_files(working).items() if kept(key)}
    puts = {key: digest for key, digest in current.items() if baseline.sha256(key) != digest}
    deletes = [key for key in baseline.objects if kept(key) and key not in current]
    return ReflectPlan(prefix=prefix, baseline=baseline, steps=_ordered(puts, deletes))


def plan_files(prefix: str, baseline: Baseline, files: Mapping[str, bytes]) -> ReflectPlan:
    """決まった物だけを書く計画（Mac の Voyager Research Engine の分析メモ・比較表など。
    消す物は無い）。"""
    puts = {
        check_key(key): sha256_hex(data)
        for key, data in files.items()
        if _reflected(key) and baseline.sha256(key) != sha256_hex(data)
    }
    return ReflectPlan(prefix=prefix, baseline=baseline, steps=_ordered(puts, ()))


class PlanProgress(Enum):
    """計画と正本を照らした結果。"""

    UNTOUCHED = "手つかず"
    PARTIAL = "途中"
    COMPLETE = "すべて済み"
    CONFLICT = "食い違い"


@dataclass(frozen=True, slots=True)
class _Judged:
    done: frozenset[str]
    pending: frozenset[str]
    conflicts: frozenset[str]


def _judge(target: VersionDir, plan: ReflectPlan) -> _Judged:
    """正本の一覧を読み、物ごとに「控えのまま」か「済んだ姿」かを決める（D37 §5.3.3）。"""
    listing = {info.key: info for info in target.list()}
    planned = {step.key: step for step in plan.steps}
    done: set[str] = set()
    pending: set[str] = set()
    conflicts: set[str] = set()
    for key in sorted(set(listing) | set(plan.baseline.objects) | set(planned)):
        if not _reflected(key):
            continue
        present = listing.get(key)
        original = plan.baseline.etag(key)
        untouched = (present is None and original is None) or (
            present is not None and present.etag == original
        )
        step = planned.get(key)
        if step is None:
            if not untouched:
                conflicts.add(key)
            continue
        if step.op == "delete":
            finished = present is None
        elif present is None:
            finished = False
        elif present.sha256 is not None:
            finished = present.sha256 == step.sha256
        elif untouched:
            # 記録のままの物（ETag が同じ）は、まだ書いていない。付記を読まなくてよい。
            finished = False
        else:
            info = target.info(key)
            finished = info is not None and info.sha256 == step.sha256
        if finished:
            done.add(key)
        elif untouched:
            pending.add(key)
        else:
            conflicts.add(key)
    return _Judged(frozenset(done), frozenset(pending), frozenset(conflicts))


def plan_progress(target: VersionDir, plan: ReflectPlan) -> PlanProgress:
    """計画がどこまで済んだか（計算機が反映の途中で消えたときの Voyager Research Engine の照らし。
    D37 §5.3.3）。"""
    judged = _judge(target, plan)
    if judged.conflicts:
        return PlanProgress.CONFLICT
    if not judged.pending:
        return PlanProgress.COMPLETE
    if not judged.done:
        return PlanProgress.UNTOUCHED
    return PlanProgress.PARTIAL


@dataclass(frozen=True, slots=True)
class ReflectResult:
    written: int
    deleted: int
    skipped: int
    bytes_written: int


def apply_plan(
    target: VersionDir, plan: ReflectPlan, source: Callable[[str], bytes]
) -> ReflectResult:
    """計画を順に反映する（済んだ操作は飛ばす）。食い違いがあれば何も書かずに `VersionDirConflict`。

    `source` は書く物の中身を返す（作業用の写しのファイルなど）。中身の SHA-256 が計画と違えば
    （作業用の写しが計画の後に変わった）書かずに `ValueError`。
    """
    if plan.prefix != target.prefix:
        raise ValueError(f"計画の版のディレクトリが違う: {plan.prefix} ≠ {target.prefix}")
    judged = _judge(target, plan)
    if judged.conflicts:
        raise VersionDirConflict(judged.conflicts)
    written = deleted = skipped = size = 0
    for step in plan.steps:
        if step.key in judged.done:
            skipped += 1
            continue
        if step.op == "delete":
            target.delete(step.key)
            deleted += 1
            continue
        data = source(step.key)
        if sha256_hex(data) != step.sha256:
            raise ValueError(f"作業用の写しが計画の後に変わった: {step.key}")
        target.write(step.key, data)
        written += 1
        size += len(data)
    return ReflectResult(written=written, deleted=deleted, skipped=skipped, bytes_written=size)


def reflect_files(target: VersionDir, files: Mapping[str, bytes], plan_path: Path) -> ReflectResult:
    """決まった物を正本に書く（Mac の Voyager Research Engine の書き込み。記録 → 計画をファイルへ
    → 反映）。

    記録は書く直前の正本の一覧（書く物は付記の SHA-256 まで読む）。計画は `plan_path` に残し、
    反映し終えたら消す。前の試みの計画が残っていて、同じ版のディレクトリに同じ物（名前と
    SHA-256）を書くものなら、その計画（とその記録）で続ける（通信の途切れの後のやり直しで、自分の
    途中までの反映を食い違いと取り違えない。D37 §5.3.3）。
    """
    wanted = {check_key(key): sha256_hex(data) for key, data in files.items() if _reflected(key)}
    plan = _resumable(plan_path, target.prefix, wanted)
    if plan is None:
        infos = []
        for info in target.list():
            if info.key in files and info.sha256 is None:
                found = target.info(info.key)
                infos.append(found if found is not None else info)
            else:
                infos.append(info)
        plan = plan_files(target.prefix, baseline_of(infos), files)
        plan.write(plan_path)
    result = apply_plan(target, plan, lambda key: bytes(files[key]))
    plan_path.unlink(missing_ok=True)
    return result


def _resumable(plan_path: Path, prefix: str, wanted: Mapping[str, str]) -> ReflectPlan | None:
    """残っている計画が同じ物を書くものなら返す（読めない・違うなら `None`）。"""
    try:
        plan = ReflectPlan.from_bytes(plan_path.read_bytes())
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if plan.prefix != prefix or any(step.op != "put" for step in plan.steps):
        return None
    planned = {step.key: step.sha256 for step in plan.steps}
    unchanged = {
        key: digest for key, digest in wanted.items() if plan.baseline.sha256(key) == digest
    }
    return plan if planned == {k: v for k, v in wanted.items() if k not in unchanged} else None


def reflect_moves(target: VersionDir, moves: Mapping[str, str], plan_path: Path) -> ReflectResult:
    """物を別の名前へ移す（退避の世代の付け替え。D37 §5.3.3「新しい名前に写して古い名前を消す」）。

    `moves` は元の名前 → 新しい名前（版のディレクトリからの相対）。元が無い物と、正本に反映しない物
    （`console.log`。正本に無い）は飛ばす。計画はすべての「書く」の後にすべての「消す」を置く
    （途中で止まっても、元を消すのは写し終えた後だけ）。元を消す順は `MOVE_LAST` の物を最後に
    （終了コードが最後）。計画は `plan_path` に残し、反映し終えたら消す。前の試みの計画が残っていて
    同じ付け替え（`resumable_moves`）なら、その計画で続ける（書く物の中身は、まだ残っている元から
    読む）。
    """
    moves = _movable(moves)
    origin = {new_name: old_name for old_name, new_name in moves.items()}
    plan = resumable_moves(plan_path, target.prefix, moves)
    if plan is None:
        infos = []
        contents: dict[str, str] = {}
        for info in target.list():
            if info.key in moves:
                found = target.info(info.key)
                if found is None or found.sha256 is None:
                    data = target.read(info.key)
                    if data is None:
                        continue
                    digest = sha256_hex(data)
                else:
                    digest = found.sha256
                contents[info.key] = digest
                infos.append(found if found is not None else info)
            else:
                infos.append(info)
        baseline = baseline_of(infos)
        puts = [Step("put", moves[key], digest) for key, digest in sorted(contents.items())]
        deletes = [Step("delete", key) for key in sorted(contents, key=_delete_rank)]
        plan = ReflectPlan(prefix=target.prefix, baseline=baseline, steps=(*puts, *deletes))
        plan.write(plan_path)

    def source(key: str) -> bytes:
        data = target.read(origin[key])
        if data is None:
            raise VersionDirConflict((origin[key],), "（移す元が書く前に無くなった）")
        return data

    result = apply_plan(target, plan, source)
    plan_path.unlink(missing_ok=True)
    return result


def _movable(moves: Mapping[str, str]) -> dict[str, str]:
    """移す物の対応（名前の形を確かめ、正本に反映しない物を除く）。"""
    for old_name, new_name in moves.items():
        check_key(old_name)
        check_key(new_name)
    return {
        old_name: new_name
        for old_name, new_name in moves.items()
        if _reflected(old_name) and _reflected(new_name)
    }


def _delete_rank(key: str) -> tuple[int, str]:
    name = PurePosixPath(key).name
    return (MOVE_LAST.index(name) if name in MOVE_LAST else -1, key)


def resumable_moves(plan_path: Path, prefix: str, moves: Mapping[str, str]) -> ReflectPlan | None:
    """残っている計画が、今回の付け替えとして続けられる形なら返す（D37 §5.3.6 の C）。

    続けられる形: 読める・同じ版のディレクトリ・すべての「書く」がすべての「消す」の前にあり、
    消す物は今回の移す元の一部で、書く物はちょうどその移し先（SHA-256 つき）。計画が無い・
    読めない・別の物なら `None`（呼び手は移し先を確かめ、既にある物を上書きしない）。
    """
    moves = _movable(moves)
    try:
        plan = ReflectPlan.from_bytes(plan_path.read_bytes())
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if plan.prefix != prefix:
        return None
    ops = [step.op for step in plan.steps]
    if "delete" in ops and "put" in ops[ops.index("delete") :]:
        return None
    if any(step.op == "put" and step.sha256 is None for step in plan.steps):
        return None
    deleted = [step.key for step in plan.steps if step.op == "delete"]
    written = [step.key for step in plan.steps if step.op == "put"]
    if len(set(deleted)) != len(deleted) or len(set(written)) != len(written):
        return None
    if not set(deleted) <= set(moves) or set(written) != {moves[key] for key in deleted}:
        return None
    return plan
