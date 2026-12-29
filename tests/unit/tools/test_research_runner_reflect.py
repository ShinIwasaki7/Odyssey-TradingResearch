"""版のディレクトリの反映の規則のテスト（D37 §5.3.3、仮置き 52、§10 の 2「控えと同じ・違う →
`VERSION_DIR_CONFLICT`」）。AWS を呼ばない。手元のディレクトリと偽物の S3 の両方に同じ表を当てる。
中身は人工の文字列だけ。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.fixtures.research_store import MemoryS3, memory_store
from tools.ops.research_runner.reflect import (
    COMPLETION_NAMES,
    Baseline,
    PlanProgress,
    ReflectPlan,
    Step,
    VersionDirConflict,
    apply_plan,
    plan_from_working_copy,
    plan_progress,
    reflect_files,
    reflect_moves,
)
from tools.ops.research_runner.store import (
    LocalStore,
    ObjectStore,
    StoreUnavailable,
    VersionDir,
    version_prefix,
)
from tools.ops.research_runner.workcopy import fetch_version_dir

PREFIX = version_prefix("e", 1)


def _local(root: Path) -> tuple[ObjectStore, MemoryS3 | None]:
    return LocalStore(root / "store"), None


def _s3(root: Path) -> tuple[ObjectStore, MemoryS3 | None]:
    client = MemoryS3(page_size=3)
    return memory_store(client), client


Maker = Callable[[Path], tuple[ObjectStore, "MemoryS3 | None"]]
IMPLEMENTATIONS = pytest.mark.parametrize("make", [_local, _s3], ids=["local", "s3"])

ORIGINAL = {
    "launch.json": b'{"job": "j-1"}',
    "experiment_manifest.json": b"{}",
    "search/old.json": b"old",
}


def _seed(store: ObjectStore) -> VersionDir:
    target = VersionDir(store, PREFIX)
    for name, data in ORIGINAL.items():
        target.write(name, data)
    return target


def _contents(target: VersionDir) -> dict[str, bytes]:
    return {info.key: target.read(info.key) or b"" for info in target.list()}


def _work(tmp_path: Path, target: VersionDir) -> tuple[Path, ReflectPlan]:
    """取ってきて、コマンドが書いた・変えた・消した姿の作業用の写しと、その計画を作る。"""
    working = tmp_path / "work"
    baseline = fetch_version_dir(target, working)
    (working / "experiment_manifest.json").write_bytes(b'{"run": 1}')
    (working / "search").mkdir(exist_ok=True)
    (working / "search" / "ledger_execution.json").write_bytes(b"binding")
    (working / "search" / "units.parquet").write_bytes(b"units")
    (working / "search" / "old.json").unlink()
    (working / "exit_code.txt").write_bytes(b"0\n")
    (working / "finished_at_utc.txt").write_bytes(b"2026-12-06T00:00:00Z\n")
    (working / "console.log").write_bytes(b"never reflected")
    return working, plan_from_working_copy(PREFIX, baseline, working)


def _source(working: Path) -> Callable[[str], bytes]:
    return lambda key: (working / key).read_bytes()


def test_the_plan_writes_marks_last_and_never_reflects_the_console_log(tmp_path: Path) -> None:
    target = _seed(LocalStore(tmp_path / "store"))
    _, plan = _work(tmp_path, target)
    assert [(step.op, step.key) for step in plan.steps] == [
        ("put", "experiment_manifest.json"),
        ("put", "search/units.parquet"),
        ("delete", "search/old.json"),
        ("put", "search/ledger_execution.json"),
        ("put", "finished_at_utc.txt"),
        ("put", "exit_code.txt"),
    ]
    marks = [step.key.rsplit("/", 1)[-1] for step in plan.steps[-3:]]
    assert marks == [name for name in COMPLETION_NAMES if name in marks]
    assert ReflectPlan.from_bytes(plan.to_bytes()) == plan


def _retired_search(tmp_path: Path, target: VersionDir) -> tuple[Path, ReflectPlan]:
    """実行し直しの退避で `search/` を `search.1/` へ移し、新しい束縛の記録を作る前に終わった姿。"""
    for name, data in {
        "search/ledger_execution.json": b"old binding",
        "search/units.parquet": b"old units",
        "search/exit_code.txt": b"0\n",
    }.items():
        target.write(name, data)
    working = tmp_path / "work"
    baseline = fetch_version_dir(target, working)
    (working / "search").rename(working / "search.1")
    return working, plan_from_working_copy(PREFIX, baseline, working)


def test_a_retired_mark_is_deleted_only_after_its_new_name_is_written(tmp_path: Path) -> None:
    target = _seed(LocalStore(tmp_path / "store"))
    _, plan = _retired_search(tmp_path, target)
    order = [(step.op, step.key) for step in plan.steps]
    for name in ("ledger_execution.json", "exit_code.txt"):
        assert order.index(("put", f"search.1/{name}")) < order.index(("delete", f"search/{name}"))
    assert order[-2:] == [
        ("delete", "search/exit_code.txt"),
        ("delete", "search/ledger_execution.json"),
    ]


@IMPLEMENTATIONS
def test_a_reflection_cut_before_the_retired_mark_is_written_keeps_the_original(
    make: Maker, tmp_path: Path
) -> None:
    store, _ = make(tmp_path)
    target = _seed(store)
    working, plan = _retired_search(tmp_path, target)

    def cut(key: str) -> bytes:
        if key == "search.1/ledger_execution.json":
            raise RuntimeError("計算機が消えた")
        return (working / key).read_bytes()

    with pytest.raises(RuntimeError, match="計算機が消えた"):
        apply_plan(target, plan, cut)
    assert target.read("search/ledger_execution.json") == b"old binding"
    assert plan_progress(target, plan) is PlanProgress.PARTIAL
    apply_plan(target, plan, _source(working))
    assert target.read("search.1/ledger_execution.json") == b"old binding"
    assert target.read("search/ledger_execution.json") is None
    assert plan_progress(target, plan) is PlanProgress.COMPLETE


def test_a_plan_with_an_unknown_operation_is_refused() -> None:
    raw = (
        b'{"schema_version": 1, "prefix": "p", "baseline": {},'
        b' "steps": [{"op": "rename", "key": "a"}]}'
    )
    with pytest.raises(ValueError, match="操作が違う"):
        ReflectPlan.from_bytes(raw)


@IMPLEMENTATIONS
def test_reflecting_the_working_copy_makes_the_store_match_it(make: Maker, tmp_path: Path) -> None:
    store, _ = make(tmp_path)
    target = _seed(store)
    working, plan = _work(tmp_path, target)
    assert plan_progress(target, plan) is PlanProgress.UNTOUCHED
    result = apply_plan(target, plan, _source(working))
    assert (result.written, result.deleted, result.skipped) == (5, 1, 0)
    expected = {
        path.relative_to(working).as_posix(): path.read_bytes()
        for path in working.rglob("*")
        if path.is_file() and path.name != "console.log"
    }
    assert _contents(target) == expected
    assert plan_progress(target, plan) is PlanProgress.COMPLETE
    again = apply_plan(target, plan, _source(working))
    assert (again.written, again.deleted, again.skipped) == (0, 0, 6)


@IMPLEMENTATIONS
@pytest.mark.parametrize(
    "foreign",
    ["changed", "added", "removed", "planned_key_changed"],
)
def test_a_foreign_change_stops_before_writing_anything(
    make: Maker, tmp_path: Path, foreign: str
) -> None:
    store, _ = make(tmp_path)
    target = _seed(store)
    working, plan = _work(tmp_path, target)
    if foreign == "changed":
        target.write("launch.json", b'{"job": "other"}')
    elif foreign == "added":
        target.write("report.md", b"someone else")
    elif foreign == "removed":
        target.delete("launch.json")
    else:
        target.write("exit_code.txt", b"1\n")
    before = _contents(target)
    with pytest.raises(VersionDirConflict) as caught:
        apply_plan(target, plan, _source(working))
    assert caught.value.keys
    assert _contents(target) == before
    assert plan_progress(target, plan) is PlanProgress.CONFLICT


@IMPLEMENTATIONS
def test_a_reflection_cut_in_the_middle_resumes_from_the_same_plan(
    make: Maker, tmp_path: Path
) -> None:
    store, _ = make(tmp_path)
    target = _seed(store)
    working, plan = _work(tmp_path, target)
    calls = {"n": 0}

    def flaky(key: str) -> bytes:
        calls["n"] += 1
        if calls["n"] == 3:
            raise StoreUnavailable("通信が途切れた（試験）")
        return (working / key).read_bytes()

    with pytest.raises(StoreUnavailable):
        apply_plan(target, plan, flaky)
    assert plan_progress(target, plan) is PlanProgress.PARTIAL
    result = apply_plan(target, plan, _source(working))
    # 書いた 2 つと消した 1 つは済んでいる（飛ばす）。完成の印の 3 つはまだ。
    assert (result.skipped, result.written, result.deleted) == (3, 3, 0)
    assert plan_progress(target, plan) is PlanProgress.COMPLETE


def test_a_working_copy_changed_after_planning_is_not_written(tmp_path: Path) -> None:
    target = _seed(LocalStore(tmp_path / "store"))
    working, plan = _work(tmp_path, target)
    (working / "experiment_manifest.json").write_bytes(b"changed after the plan")
    with pytest.raises(ValueError, match="計画の後に変わった"):
        apply_plan(target, plan, _source(working))
    assert target.read("experiment_manifest.json") == b"{}"


def test_a_plan_for_another_version_dir_is_refused(tmp_path: Path) -> None:
    target = _seed(LocalStore(tmp_path / "store"))
    _, plan = _work(tmp_path, target)
    other = VersionDir(target.store, version_prefix("e", 2))
    with pytest.raises(ValueError, match="計画の版のディレクトリが違う"):
        apply_plan(other, plan, lambda key: b"")


# --- Mac の Voyager Research Engine の書き込み（分析メモ・比較表）と退避 --------------------------


@IMPLEMENTATIONS
def test_reflect_files_writes_and_removes_its_plan(make: Maker, tmp_path: Path) -> None:
    store, _ = make(tmp_path)
    target = _seed(store)
    plan_path = tmp_path / "state" / "cloud" / "reflect" / "card--analyst.json"
    files = {"analysis/analysis_memo.md": b"memo", "analysis/comparison.md": b"table"}
    result = reflect_files(target, files, plan_path)
    assert result.written == 2
    assert target.read("analysis/analysis_memo.md") == b"memo"
    assert not plan_path.exists()
    again = reflect_files(target, files, plan_path)
    assert again.written == 0


class _Cut:
    """`write` か `delete` を決まった回で失敗させる保存先（ほかの操作はそのまま渡す）。"""

    def __init__(self, inner: ObjectStore, *, write_at: int = 0, delete_at: int = 0) -> None:
        self._inner = inner
        self.counts = {"write": 0, "delete": 0}
        self.limits = {"write": write_at, "delete": delete_at}

    def _count(self, operation: str) -> None:
        self.counts[operation] += 1
        if self.counts[operation] == self.limits[operation]:
            raise StoreUnavailable("通信が途切れた（試験）")

    def write(self, key: str, data: bytes) -> object:
        self._count("write")
        return self._inner.write(key, data)

    def delete(self, key: str) -> None:
        self._count("delete")
        self._inner.delete(key)

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


def _cut(store: ObjectStore, **limits: int) -> VersionDir:
    return VersionDir(_Cut(store, **limits), PREFIX)  # type: ignore[arg-type]


@IMPLEMENTATIONS
def test_reflect_files_resumes_its_own_partial_reflection(make: Maker, tmp_path: Path) -> None:
    store, _ = make(tmp_path)
    target = _seed(store)
    plan_path = tmp_path / "plan.json"
    files = {"analysis/analysis_memo.md": b"memo", "analysis/comparison.md": b"table"}
    with pytest.raises(StoreUnavailable):
        reflect_files(_cut(store, write_at=2), files, plan_path)
    assert plan_path.exists()
    result = reflect_files(target, files, plan_path)
    assert (result.written, result.skipped) == (1, 1)
    assert not plan_path.exists()


@IMPLEMENTATIONS
def test_reflect_moves_copies_before_deleting_and_resumes(make: Maker, tmp_path: Path) -> None:
    store, _ = make(tmp_path)
    target = _seed(store)
    target.write("exit_code.txt", b"1\n")
    plan_path = tmp_path / "move.json"
    moves = {
        "launch.json": "runner_attempts/1/launch.json",
        "exit_code.txt": "runner_attempts/1/exit_code.txt",
        "time.log": "runner_attempts/1/time.log",  # 無い物は飛ばす
    }
    with pytest.raises(StoreUnavailable):
        reflect_moves(_cut(store, delete_at=1), moves, plan_path)
    # 写し終えた後で止まった: 元はまだある（消すのは写し終えた後だけ）。
    assert target.read("launch.json") == ORIGINAL["launch.json"]
    assert target.read("runner_attempts/1/launch.json") == ORIGINAL["launch.json"]
    reflect_moves(target, moves, plan_path)
    assert target.read("launch.json") is None
    assert target.read("exit_code.txt") is None
    assert target.read("runner_attempts/1/exit_code.txt") == b"1\n"
    assert target.read("runner_attempts/1/time.log") is None
    assert not plan_path.exists()


@IMPLEMENTATIONS
def test_reflect_moves_onto_a_foreign_object_is_a_conflict(make: Maker, tmp_path: Path) -> None:
    store, _ = make(tmp_path)
    target = _seed(store)
    plan = ReflectPlan(
        PREFIX,
        fetch_version_dir(target, tmp_path / "w"),
        (Step("put", "runner_attempts/1/launch.json", "0" * 64), Step("delete", "launch.json")),
    )
    target.write("runner_attempts/1/launch.json", b"someone else")
    with pytest.raises(VersionDirConflict):
        apply_plan(target, plan, lambda key: b"")


def test_the_baseline_does_not_follow_later_changes_of_the_given_mapping() -> None:
    """記録は作るときに複製して読み取り専用にする（計画の後に呼び手の辞書が変わっても、比べる基準が
    変わらない。Codex の取り込み後 3 巡目の指摘）。"""
    given: dict[str, tuple[str, str | None]] = {"a.txt": ('"e1"', "1" * 64)}
    baseline = Baseline(given)
    plan = ReflectPlan(PREFIX, baseline, ())
    given["a.txt"] = ('"e2"', "2" * 64)
    given["b.txt"] = ('"e3"', None)
    assert plan.baseline.etag("a.txt") == '"e1"'
    assert plan.baseline.etag("b.txt") is None
    with pytest.raises(TypeError):
        baseline.objects["c.txt"] = ('"e4"', None)  # type: ignore[index]
    assert Baseline.from_json(baseline.to_json()) == baseline
