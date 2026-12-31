"""run の詳細の上げ込み（D37 §5.2 の手順 7 の (a)〜(c)、仮置き 12）。偽物の保存先で試す。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fixtures.cloud_compute import FakeObjectStore
from tools.cloud.compute_agent.upload import (
    RESULT_DIGEST_METADATA,
    UploadResult,
    run_body_digest,
    upload_other_outputs,
    upload_runs,
)

RUN = "1" * 64
STAGING = "jobs/j/staging/"


def _write_run(out: Path, *, trades: bytes = b"t1", commit: str = "c1") -> Path:
    run = out / "runs" / RUN
    (run / "tables").mkdir(parents=True, exist_ok=True)
    (run / "tables" / "trades.csv").write_bytes(trades)
    (run / "config.json").write_bytes(b"{}")
    manifest = {"run_id": RUN, "git_commit": commit, "git_dirty": False, "files": 2}
    (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (run / "result.json").write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    return run


def _write_eval(run: Path, eval_id: str, digest: str) -> None:
    directory = run / "eval" / eval_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "metrics.json").write_bytes(b"m-" + eval_id.encode())
    (directory / "evaluation.json").write_text(
        json.dumps({"result_digest": digest}), encoding="utf-8"
    )


def _upload(
    store: FakeObjectStore, out: Path, inputs: dict[str, str] | None = None
) -> UploadResult:
    return upload_runs(
        store, out_root=out, output_prefix="", staging_prefix=STAGING, inputs=inputs or {}
    )


def test_case_a_copies_with_manifest_last(tmp_path: Path) -> None:
    store = FakeObjectStore()
    run = _write_run(tmp_path)
    _write_eval(run, "e1", "d1")
    result = _upload(store, tmp_path)
    assert result.conflicts == []
    copies = [key for op, key in store.calls if op == "copy"]
    body = [key for key in copies if "/eval/" not in key]
    assert body[-1] == f"runs/{RUN}/manifest.json"
    evals = [key for key in copies if "/eval/" in key]
    assert evals[-1] == f"runs/{RUN}/eval/e1/evaluation.json"
    assert copies.index(body[-1]) < copies.index(evals[0])
    head = store.head(f"runs/{RUN}/manifest.json")
    assert head is not None and head.metadata[RESULT_DIGEST_METADATA] == run_body_digest(run)
    assert result.objects == 6


def test_case_b_same_content_is_not_copied_even_from_another_commit(tmp_path: Path) -> None:
    store = FakeObjectStore()
    _write_run(tmp_path / "first")
    _upload(store, tmp_path / "first")
    before = dict(store.objects)
    _write_run(tmp_path / "second", commit="c2")  # コミットだけ違う（run の識別子に入らない）
    result = _upload(store, tmp_path / "second")
    assert result.conflicts == [] and result.objects == 0
    assert {k: v for k, v in store.objects.items() if not k.startswith(STAGING)} == {
        k: v for k, v in before.items() if not k.startswith(STAGING)
    }


def test_case_c_different_content_is_a_conflict_and_not_copied(tmp_path: Path) -> None:
    store = FakeObjectStore()
    _write_run(tmp_path / "first")
    _upload(store, tmp_path / "first")
    original = store.objects[f"runs/{RUN}/tables/trades.csv"].data
    _write_run(tmp_path / "second", trades=b"t2")
    result = _upload(store, tmp_path / "second")
    assert [c["kind"] for c in result.conflicts] == ["RUN_ARTIFACT_CONFLICT"]
    assert store.objects[f"runs/{RUN}/tables/trades.csv"].data == original


def test_evaluation_of_a_conflicting_body_is_not_published(tmp_path: Path) -> None:
    """本体が食い違った run の新しい評価は写さない（PR #324 の Codex の 3 巡目の指摘）。"""
    store = FakeObjectStore()
    _write_run(tmp_path / "first")
    _upload(store, tmp_path / "first")
    run2 = _write_run(tmp_path / "second", trades=b"t2")
    _write_eval(run2, "e2", "d2")
    result = _upload(store, tmp_path / "second")
    assert [c["path"] for c in result.conflicts] == [f"runs/{RUN}/"]
    assert not any(key.startswith(f"runs/{RUN}/eval/") for key in store.objects)
    assert result.objects == 0


def test_marker_without_digest_is_a_conflict(tmp_path: Path) -> None:
    store = FakeObjectStore()
    store.seed(f"runs/{RUN}/manifest.json", b"{}")  # 移すツールが上げた run（付記なし）
    _write_run(tmp_path)
    result = _upload(store, tmp_path)
    assert len(result.conflicts) == 1


def test_new_evaluation_is_copied_when_body_exists(tmp_path: Path) -> None:
    store = FakeObjectStore()
    run = _write_run(tmp_path / "first")
    _write_eval(run, "e1", "d1")
    _upload(store, tmp_path / "first")
    run2 = _write_run(tmp_path / "second")
    _write_eval(run2, "e1", "d1")
    _write_eval(run2, "e2", "d2")
    result = _upload(store, tmp_path / "second")
    assert result.conflicts == []
    assert f"runs/{RUN}/eval/e2/evaluation.json" in store.objects
    copied = [key for op, key in store.calls[-20:] if op == "copy"]
    assert all("/eval/e2/" in key for key in copied[-2:])


def test_evaluation_with_other_digest_is_a_conflict(tmp_path: Path) -> None:
    store = FakeObjectStore()
    run = _write_run(tmp_path / "first")
    _write_eval(run, "e1", "d1")
    _upload(store, tmp_path / "first")
    run2 = _write_run(tmp_path / "second")
    _write_eval(run2, "e1", "other")
    result = _upload(store, tmp_path / "second")
    assert [c["path"] for c in result.conflicts] == [f"runs/{RUN}/eval/e1/"]


@pytest.mark.parametrize(
    "damage",
    ["no_manifest", "no_result", "truncated_result", "truncated_manifest"],
)
def test_unfinished_run_body_is_incomplete_and_not_uploaded(tmp_path: Path, damage: str) -> None:
    """manifest の後・result の前に落ちた run に完成の印を付けない（Codex の 1 巡目の指摘）。"""
    store = FakeObjectStore()
    run = _write_run(tmp_path)
    _write_eval(run, "e1", "d1")
    if damage == "no_manifest":
        (run / "manifest.json").unlink()
    elif damage == "no_result":
        (run / "result.json").unlink()
    elif damage == "truncated_result":
        (run / "result.json").write_text('{"status": "comp', encoding="utf-8")
    else:
        (run / "manifest.json").write_text('{"run_id"', encoding="utf-8")
    result = _upload(store, tmp_path)
    assert result.incomplete == [f"runs/{RUN}/"]
    assert store.objects == {}


def test_unchanged_inputs_are_not_uploaded(tmp_path: Path) -> None:
    from tools.cloud.compute_agent.store import file_sha256

    store = FakeObjectStore()
    run = _write_run(tmp_path)
    inputs = {
        f"runs/{RUN}/{p.relative_to(run).as_posix()}": file_sha256(p)
        for p in run.rglob("*")
        if p.is_file()
    }
    result = _upload(store, tmp_path, inputs)
    assert result.objects == 0 and store.calls == []


def test_retry_after_partial_copy_finishes(tmp_path: Path) -> None:
    store = FakeObjectStore()
    _write_run(tmp_path)
    store.fail["copy"] = 1
    with pytest.raises(Exception, match="偽物の失敗"):
        _upload(store, tmp_path)
    assert f"runs/{RUN}/manifest.json" not in store.objects  # 読む側には「無い」
    result = _upload(store, tmp_path)
    assert result.conflicts == []
    assert f"runs/{RUN}/manifest.json" in store.objects


def test_other_outputs_use_if_none_match(tmp_path: Path) -> None:
    store = FakeObjectStore()
    repro = tmp_path / "runs" / "reproductions" / "exp_a" / "v1"
    repro.mkdir(parents=True)
    (repro / "report.json").write_bytes(b"r")
    (repro / "console.log").write_bytes(b"c")
    vd = tmp_path / "runs" / "experiments" / "exp_a" / "v1"
    vd.mkdir(parents=True)
    (vd / "x.txt").write_bytes(b"x")

    def other() -> UploadResult:
        return upload_other_outputs(
            store,
            out_root=tmp_path,
            output_prefix="",
            inputs={},
            skip_prefixes=("runs/experiments/exp_a/v1/",),
            exclude_names=frozenset({"console.log"}),
        )

    result = other()
    assert store.keys() == ["runs/reproductions/exp_a/v1/report.json"]
    assert result.objects == 1
    again = other()
    assert again.conflicts == [] and again.objects == 0
    (repro / "report.json").write_bytes(b"changed")
    third = other()
    assert [c["kind"] for c in third.conflicts] == ["RUN_ARTIFACT_CONFLICT"]
    assert store.text("runs/reproductions/exp_a/v1/report.json") == "r"


@pytest.mark.parametrize("content", ['{"result_dig', '{"other": 1}', "[]"])
def test_unfinished_evaluation_is_incomplete_not_a_conflict(tmp_path: Path, content: str) -> None:
    store = FakeObjectStore()
    run = _write_run(tmp_path)
    _write_eval(run, "e1", "d1")
    (run / "eval" / "e1" / "evaluation.json").write_text(content, encoding="utf-8")
    result = _upload(store, tmp_path)
    assert result.conflicts == []
    assert result.incomplete == [f"runs/{RUN}/eval/e1/"]
    assert f"runs/{RUN}/manifest.json" in store.objects
    assert store.keys(f"runs/{RUN}/eval/") == []


def test_later_complete_rerun_is_uploaded_after_an_unfinished_one(tmp_path: Path) -> None:
    """不完全な run を上げなければ、次の正しい実行し直しは (a) で上がる。"""
    store = FakeObjectStore()
    run = _write_run(tmp_path / "first")
    (run / "result.json").write_text("{", encoding="utf-8")
    assert _upload(store, tmp_path / "first").incomplete == [f"runs/{RUN}/"]
    _write_run(tmp_path / "second")
    result = _upload(store, tmp_path / "second")
    assert result.conflicts == [] and f"runs/{RUN}/manifest.json" in store.objects


def test_link_in_one_run_does_not_stop_the_others(tmp_path: Path) -> None:
    """リンクのある run だけを上げずに残し、後の完成した run とほかの成果物は上げる。

    PR #324 の Codex の 4 巡目の指摘（D37 §5.2.1 の 16）。
    """
    store = FakeObjectStore()
    first = tmp_path / "runs" / ("0" * 64)
    (first / "tables").mkdir(parents=True)
    (first / "tables" / "trades.csv").write_bytes(b"t0")
    (first / "tables" / "link.csv").symlink_to(first / "tables" / "trades.csv")
    (first / "manifest.json").write_text(json.dumps({"run_id": "0"}), encoding="utf-8")
    (first / "result.json").write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    _write_run(tmp_path)  # 名前の順で後の run（"1" * 64）
    result = _upload(store, tmp_path)
    assert [item["path"] for item in result.unsupported] == [f"runs/{'0' * 64}/"]
    assert result.conflicts == []
    assert f"runs/{RUN}/manifest.json" in store.objects
    assert store.keys(f"runs/{'0' * 64}/") == []


@pytest.mark.parametrize("where", ["eval_dir", "eval_root"])
def test_link_in_evaluation_is_refused_alone(tmp_path: Path, where: str) -> None:
    store = FakeObjectStore()
    run = _write_run(tmp_path)
    if where == "eval_dir":
        _write_eval(run, "e1", "d1")
        (run / "eval" / "e2").symlink_to(run / "eval" / "e1")
        expected = f"runs/{RUN}/eval/e2/"
    else:
        target = tmp_path / "elsewhere"
        target.mkdir()
        (run / "eval").symlink_to(target)
        expected = f"runs/{RUN}/eval/"
    result = _upload(store, tmp_path)
    assert [item["path"] for item in result.unsupported] == [expected]
    assert f"runs/{RUN}/manifest.json" in store.objects  # 本体は上げた
    if where == "eval_dir":
        assert f"runs/{RUN}/eval/e1/evaluation.json" in store.objects


def test_other_outputs_skip_links_and_keep_going(tmp_path: Path) -> None:
    store = FakeObjectStore()
    (tmp_path / "repro").mkdir()
    (tmp_path / "repro" / "a.txt").write_bytes(b"a")
    (tmp_path / "repro" / "b.txt").symlink_to(tmp_path / "repro" / "a.txt")
    (tmp_path / "linked_dir").symlink_to(tmp_path / "repro")
    result = upload_other_outputs(
        store,
        out_root=tmp_path,
        output_prefix="",
        inputs={},
        skip_prefixes=(),
        exclude_names=frozenset(),
    )
    assert sorted(item["path"] for item in result.unsupported) == ["linked_dir", "repro/b.txt"]
    assert store.keys() == ["repro/a.txt"]


def test_failed_unit_diagnostics_are_handed_over_and_not_published(tmp_path: Path) -> None:
    """失敗診断だけの run は、書きかけの run に数えず、run の保存先にも上げない（D06 §4.4）。"""
    run = tmp_path / "runs" / RUN
    run.mkdir(parents=True)
    (run / "failed_unit.001.json").write_text("{}", encoding="utf-8")
    store = FakeObjectStore()
    result = _upload(store, tmp_path)
    assert result.incomplete == []
    assert result.failed_units == {f"runs/{RUN}/failed_unit.001.json": run / "failed_unit.001.json"}
    assert store.calls == []
    # ほかの書きかけのファイルが混じれば、今までどおり書きかけの run に数える。
    (run / "FILLS.parquet").write_bytes(b"x")
    assert _upload(store, tmp_path).incomplete == [f"runs/{RUN}/"]


def test_failed_unit_diagnostics_beside_a_finished_run_are_not_part_of_it(tmp_path: Path) -> None:
    """前からある完成した run に失敗診断が並んでも、run は同じ中身のままで、診断だけを係へ渡す。"""
    store = FakeObjectStore()
    run = _write_run(tmp_path)
    before = run_body_digest(run)
    assert _upload(store, tmp_path).objects == 4
    (run / "failed_unit.001.json").write_text("{}", encoding="utf-8")
    assert run_body_digest(run) == before

    result = _upload(store, tmp_path)
    assert (result.conflicts, result.incomplete, result.objects) == ([], [], 0)
    assert list(result.failed_units) == [f"runs/{RUN}/failed_unit.001.json"]
    # 保存先に旧い run が無くても、診断は run と一緒に公開しない。
    fresh = FakeObjectStore()
    assert _upload(fresh, tmp_path).objects == 4
    assert not any("failed_unit" in key for key in fresh.keys(""))
