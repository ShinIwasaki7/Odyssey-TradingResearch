"""幅の表の版を AWS に渡す仕組み（D37 §6.5）。人工の表と偽物の保存先だけで試す。

**2024 年以降の部分を持つ後継の版は、写すツール・計算機の係・手で 1 本出すツールのどれでも扱えない**
ことを確かめる（Voyager Research Engine の道は `test_research_runner_spread_tables.py`）。
"""

from __future__ import annotations

import dataclasses
import io
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.marketdata.adapters.spread_table_store import load_spread_table
from odyssey_fx.marketdata.domain import spread_table as sp
from tests.fixtures.cloud_migration import FakeS3
from tests.fixtures.spread_table import write_spread_successor, write_spread_version
from tests.unit.tools.test_cloud_compute_agent_flow import JOB, Setup
from tools.cloud import one_job, spread_transfer
from tools.cloud.compute_agent import agent as agents
from tools.cloud.compute_agent import job as jobs
from tools.cloud.migration.classify import (
    RESEARCH,
    SPREAD_CORRECTION_RULE,
    ClassifyError,
    RouteFacts,
    classify,
    local_facts,
)
from tools.cloud.migration.inventory import (
    Inventory,
    InventoryError,
    build_inventory,
    check_local,
)
from tools.cloud.migration.store import MigrationStore
from tools.cloud.migration.transfer import upload, verify

NOW = datetime(2026, 12, 29, tzinfo=UTC)
BOTH = {"manifest.json", "table.csv"}


@dataclasses.dataclass
class Tables:
    """人工のリポジトリの、研究期間だけの版と、その後継の版。"""

    root: Path
    research: sp.SpreadTableRef
    successor: sp.SpreadTableRef

    @property
    def directory(self) -> Path:
        return self.root / "data" / "spread_tables"

    def source(self, ref: sp.SpreadTableRef) -> str:
        return f"data/spread_tables/{ref.version_id}"

    def file(self, ref: sp.SpreadTableRef, name: str) -> Path:
        return self.directory / ref.version_id / name

    def pin(self, *refs: sp.SpreadTableRef) -> None:
        """研究ポリシーのファイル（要る欄だけの人工の物）に版を固定させる。"""
        policies = self.root / "configs" / "policies" / "research"
        policies.mkdir(parents=True, exist_ok=True)
        for number, ref in enumerate(refs, start=7):
            (policies / f"research_policy_v{number}.yaml").write_text(
                json.dumps(
                    {
                        "evaluation_standard": {
                            "comparison_basis": {
                                "symbols": {"USDJPY": {"spread_table": dataclasses.asdict(ref)}}
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

    def plan(self, *sources: str) -> Inventory:
        return build_inventory(
            self.root, sources, tracked=frozenset(), facts=local_facts(self.root), now=NOW
        )


@pytest.fixture
def tables(tmp_path: Path) -> Tables:
    root = tmp_path / "main"
    directory = root / "data" / "spread_tables"
    research = write_spread_version(directory)
    (directory / research.version_id / "correction.json").write_text("{}", encoding="utf-8")
    made = Tables(root, research, write_spread_successor(directory, research))
    made.pin(research)
    return made


def _edit_manifest(path: Path, **changes: object) -> None:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.update(changes)
    path.write_text(json.dumps(manifest), encoding="utf-8")


# --- 判定 --------------------------------------------------------------------------------------


def test_only_the_research_version_is_transferable(tables: Tables) -> None:
    data = tables.file(tables.research, "manifest.json").read_bytes()
    expected = json.loads(data)["table"]["sha256"]
    version = tables.research.version_id
    assert spread_transfer.transferable_table_sha256(version, data) == expected
    sealed = tables.file(tables.successor, "manifest.json").read_bytes()
    with pytest.raises(spread_transfer.SpreadTransferRefused, match="2024 年以降"):
        spread_transfer.transferable_table_sha256(tables.successor.version_id, sealed)


def test_a_successor_record_made_to_look_like_research_is_refused(tables: Tables) -> None:
    """封印の部分の印を書き換えても、識別子と合わなくなるので通らない。"""
    path = tables.file(tables.successor, "manifest.json")
    identity = json.loads(path.read_text(encoding="utf-8"))["identity"]
    _edit_manifest(path, identity={**identity, "sealed_part": {"status": "NOT_INGESTED"}})
    with pytest.raises(spread_transfer.SpreadTransferRefused, match="識別子と合わない"):
        spread_transfer.transferable_table_sha256(tables.successor.version_id, path.read_bytes())


@pytest.mark.parametrize(
    "approval", [None, {}, {"by": " ", "at_utc": "2026-12-21T00:00:00Z"}, {"by": "x"}]
)
def test_an_unapproved_version_is_refused(tables: Tables, approval: object) -> None:
    path = tables.file(tables.research, "manifest.json")
    _edit_manifest(path, approval=approval)
    with pytest.raises(spread_transfer.SpreadTransferRefused, match="承認されていない"):
        spread_transfer.transferable_table_sha256(tables.research.version_id, path.read_bytes())


@pytest.mark.parametrize("written", [None, {}, "x", {"version_id": "short"}, {"version_id": 1}])
def test_an_unreadable_spread_table_in_a_config_is_not_read_as_absent(written: object) -> None:
    assert spread_transfer.experiment_spread_tables({"id": "x"}) == ()
    with pytest.raises(spread_transfer.SpreadTransferRefused):
        spread_transfer.experiment_spread_tables({"spread_table": written})


# --- 写すツール ----------------------------------------------------------------------------------


def test_the_migration_tool_sends_only_the_record_and_the_values(tables: Tables) -> None:
    inventory = tables.plan(tables.source(tables.research))
    prefix = tables.source(tables.research) + "/"
    assert [entry.key for entry in inventory.entries] == [
        prefix + "table.csv",
        prefix + "manifest.json",  # 完成の印は最後
    ]
    assert {entry.area for entry in inventory.entries} == {RESEARCH}
    assert all(entry.keep_on_mac for entry in inventory.entries)
    assert [item.rule for item in inventory.skipped] == [SPREAD_CORRECTION_RULE]
    s3 = FakeS3()
    store = MigrationStore(bucket=s3.bucket, client=s3)
    facts = local_facts(tables.root)
    assert upload(inventory, tables.root, store, facts=facts, out=io.StringIO()).complete
    sent = {key for key in s3.objects if key.startswith(("data/", "sealed/"))}
    assert sent == {prefix + name for name in BOTH}
    assert verify(inventory, tables.root, store, out=io.StringIO()).complete


@pytest.mark.parametrize("whole", [False, True])
def test_the_migration_tool_refuses_the_successor(tables: Tables, whole: bool) -> None:
    """後継の版は、研究ポリシーが固定していても、保存先ごと指定しても、一覧に入らない
    （`sealed/` にも送らない）。"""
    tables.pin(tables.research, tables.successor)
    source = "data/spread_tables" if whole else tables.source(tables.successor)
    with pytest.raises(InventoryError, match="扱わない"):
        tables.plan(source)


def test_the_migration_tool_refuses_a_successor_without_its_sealed_folder(tables: Tables) -> None:
    tables.pin(tables.research, tables.successor)
    shutil.rmtree(tables.file(tables.successor, "sealed"))
    with pytest.raises(InventoryError, match="2024 年以降"):
        tables.plan(tables.source(tables.successor))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("unpinned", "固定する研究ポリシー"),
        ("values", "SHA-256"),
        ("no-values", "table.csv が無い"),
        ("extra", "1 件"),
        ("link", "リンク"),
        ("staging", "渡してよい版の形でない"),
    ],
)
def test_the_migration_tool_stops_on_anything_unexpected(
    tables: Tables, change: str, message: str
) -> None:
    source = tables.source(tables.research)
    values = tables.file(tables.research, "table.csv")
    if change == "unpinned":
        shutil.rmtree(tables.root / "configs")
    elif change == "values":
        values.write_text("changed", encoding="utf-8")
    elif change == "no-values":
        values.unlink()
    elif change == "extra":
        values.with_name("20240101T0000Z.csv").write_text("x", encoding="utf-8")
    elif change == "link":
        tables.file(tables.research, "correction.json").unlink()
        tables.file(tables.research, "correction.json").symlink_to(values)
    else:
        source = "data/spread_tables/.staging-x"
        (tables.root / source).mkdir()
        (tables.root / source / "table.csv").write_text("x", encoding="utf-8")
    with pytest.raises(InventoryError, match=message) as caught:
        tables.plan(source)
    assert "20240101" not in str(caught.value)


def test_a_version_that_changed_after_the_plan_is_not_sent(tables: Tables) -> None:
    inventory = tables.plan(tables.source(tables.research))
    tables.file(tables.research, "sealed").mkdir()
    s3 = FakeS3()
    store = MigrationStore(bucket=s3.bucket, client=s3)
    with pytest.raises(InventoryError):
        upload(inventory, tables.root, store, facts=local_facts(tables.root), out=io.StringIO())
    assert s3.objects == {}


def test_the_correction_exception_covers_only_that_file(tables: Tables) -> None:
    inventory = tables.plan(tables.source(tables.research))
    check_local(inventory, tables.root)
    tables.file(tables.research, "other.json").write_text("{}", encoding="utf-8")
    with pytest.raises(InventoryError, match="一覧と違う"):
        check_local(inventory, tables.root)


def test_facts_without_the_check_refuse_spread_tables(tables: Tables) -> None:
    facts = RouteFacts(swap_table=lambda _v: True, final_run=lambda _r: False)
    with pytest.raises(ClassifyError):
        classify(tables.source(tables.research) + "/table.csv", facts=facts)


# --- 仕事の書式（版 3） ------------------------------------------------------------------------


def test_format_3_round_trips_with_and_without_a_baseline(tmp_path: Path) -> None:
    baseline = jobs.BaselineSpec("baseline_x", "", "d" * 64, ())
    for given in (None, baseline):
        spec = Setup(tmp_path / str(given is None)).spec(spread_tables=("e" * 64,), baseline=given)
        payload = jobs.job_payload(spec)
        assert payload["schema_version"] == 3
        assert payload["inputs"]["spread_tables"] == ["e" * 64]
        assert "baseline" in payload
        assert jobs.validate_spec(spec) == spec


@pytest.mark.parametrize("value", [[], ["x"], ["e" * 64, "e" * 64], "e" * 64])
def test_format_3_refuses_a_bad_list(tmp_path: Path, value: object) -> None:
    payload = jobs.job_payload(Setup(tmp_path).spec(spread_tables=("e" * 64,)))
    payload["inputs"]["spread_tables"] = value
    with pytest.raises(jobs.JobError, match="spread_tables"):
        jobs.parse_job(json.dumps(payload).encode(), expected_job_id=JOB)


# --- 計算機の係 --------------------------------------------------------------------------------


def _agent_setup(tmp_path: Path, tables: Tables, ref: sp.SpreadTableRef, **options: Any) -> Setup:
    config = json.dumps({"id": "exp_a", "version": 1, "spread_table": dataclasses.asdict(ref)})
    setup = Setup(tmp_path / "agent", experiment=config, **options)
    for name in BOTH:
        setup.store.seed(f"{tables.source(ref)}/{name}", tables.file(ref, name).read_bytes())
    return setup


def _refused(setup: Setup) -> str:
    """準備の失敗で終わり、コマンドを起動せず、表を残していないこと。理由を返す。"""
    assert setup.agent().run() == agents.EXIT_PREPARE_FAILED
    assert not setup.env_dump.exists()  # 偽のコマンドが実行されれば書く
    left = setup.tmp / "work" / "data" / "spread_tables"
    assert not left.exists() or not any(left.iterdir())
    return str(json.loads(setup.store.text(f"jobs/{JOB}/prepare_failed.json"))["reason"])


@pytest.mark.parametrize("kind", ["run", "reproduce"])
def test_the_agent_delivers_a_table_the_command_can_read(
    tmp_path: Path, tables: Tables, kind: str
) -> None:
    setup = _agent_setup(tmp_path, tables, tables.research, kind=kind)
    setup.put_job(setup.spec(spread_tables=(tables.research.version_id,)))
    assert setup.agent().run() == agents.EXIT_DONE
    root = setup.tmp / "work" / "data" / "spread_tables"
    assert isinstance(load_spread_table(root, tables.research), sp.SpreadTable)
    assert not any("spread_tables" in key for key in setup.store.written())


def test_the_agent_refuses_the_successor(tmp_path: Path, tables: Tables) -> None:
    """2 つのファイルだけが置かれていても、記録の封印の部分で断る。"""
    setup = _agent_setup(tmp_path, tables, tables.successor)
    setup.put_job(setup.spec(spread_tables=(tables.successor.version_id,)))
    assert "2024 年以降" in _refused(setup)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("extra", "渡す物でない名前"),
        ("no-values", "table.csv が無い"),
        ("values", "SHA-256"),
        ("absent", "が無い"),
        ("late", "準備の枠"),
    ],
)
def test_the_agent_stops_before_the_command(
    tmp_path: Path, tables: Tables, change: str, message: str
) -> None:
    setup = _agent_setup(tmp_path, tables, tables.research)
    prefix = tables.source(tables.research)
    if change == "extra":
        setup.store.seed(f"{prefix}/sealed/USDJPY/20240101T0000Z.csv", b"x")
    elif change == "no-values":
        del setup.store.objects[f"{prefix}/table.csv"]
    elif change == "values":
        setup.store.seed(f"{prefix}/table.csv", b"changed")
    elif change == "absent":
        for name in BOTH:
            del setup.store.objects[f"{prefix}/{name}"]
    else:
        setup.system.clock = agents.PREPARE_SECONDS + 1
    setup.put_job(setup.spec(spread_tables=(tables.research.version_id,)))
    reason = _refused(setup)
    assert message in reason and "20240101" not in reason


def test_an_old_job_without_the_table_does_not_start(tmp_path: Path, tables: Tables) -> None:
    """幅の表を知らない古い Voyager Research Engine が書いた仕事（版 1）では、
    表なしで実行しない。"""
    setup = _agent_setup(tmp_path, tables, tables.research)
    setup.put_job(setup.spec())
    assert json.loads(setup.store.text(f"jobs/{JOB}/job.json"))["schema_version"] == 1
    assert "仕事の書式の一覧が違う" in _refused(setup)


def test_a_table_the_experiment_does_not_use_does_not_start(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    setup.put_job(setup.spec(spread_tables=("e" * 64,)))
    assert "仕事の書式の一覧が違う" in _refused(setup)


def test_the_agent_reads_the_experiment_named_in_the_arguments(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    argv = ("experiment", "run", "--experiment", "configs/experiments/absent.yaml")
    setup.put_job(setup.spec(argv=argv))
    assert "absent.yaml を読めない" in _refused(setup)


# --- 手で 1 本出すツール -------------------------------------------------------------------------


def _commit(tables: Tables, ref: sp.SpreadTableRef) -> str:
    config = tables.root / "configs" / "experiments" / "exp.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    content = {"id": "exp", "version": 1, "spread_table": dataclasses.asdict(ref)}
    config.write_text(json.dumps(content), encoding="utf-8")
    git = ["git", "-C", str(tables.root), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    done = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def test_one_job_accepts_only_the_table_of_the_experiment(tables: Tables) -> None:
    commit = _commit(tables, tables.research)
    experiment = "configs/experiments/exp.yaml"
    version = tables.research.version_id
    one_job.check_spread_tables(tables.root, commit, experiment, (version,))
    for given in ((), (tables.successor.version_id,)):
        with pytest.raises(one_job.OneJobError, match="要る物"):
            one_job.check_spread_tables(tables.root, commit, experiment, given)


def test_submit_with_the_successor_calls_nothing(
    tables: Tables, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`submit --go` でも、AWS の口を作る前に止まり、仕事の書式を置かない。"""
    commit = _commit(tables, tables.successor)
    subprocess.run(
        ["git", "-C", str(tables.root), "update-ref", "refs/remotes/origin/main", commit],
        check=True,
    )
    called: list[str] = []
    monkeypatch.setattr(one_job, "_clients", lambda *_: called.append("clients"))
    monkeypatch.setattr(one_job, "submit", lambda *_, **__: called.append("submit"))
    argv = ["submit", "--bucket", "test-bucket", "--job-id", JOB, "--commit", commit]
    argv += ["--experiment", "configs/experiments/exp.yaml", "--time-limit-hours", "1"]
    argv += ["--spread-table", tables.successor.version_id, "--repo", str(tables.root), "--go"]
    out = io.StringIO()
    assert one_job.main(argv, out=out) == 1
    assert called == [] and out.getvalue() == ""
    assert "2024 年以降" in capsys.readouterr().err


def test_one_job_refuses_the_successor(tables: Tables) -> None:
    commit = _commit(tables, tables.successor)
    with pytest.raises(one_job.OneJobError, match="2024 年以降"):
        one_job.check_spread_tables(
            tables.root, commit, "configs/experiments/exp.yaml", (tables.successor.version_id,)
        )
