"""計算機の係の手順 1〜8 を端から端まで（D37 §5.2・§10 の 4）。AWS を呼ばない。

保存先と計算機の操作は偽物（`tests/fixtures/cloud_compute.py`）、リポジトリは一時の git の
リポジトリ、実行するコマンドは `odyssey-fx experiment …` の代わりの小さな Python のスクリプト
（引数の `--out` の下に run の詳細と版のディレクトリの物を書く）。
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import botocore.credentials
import botocore.session
import pytest

from odyssey_fx.app.baseline_source import NOT_DELIVERED_FILE
from tests.fixtures.cloud_compute import BUCKET, FakeObjectStore, FakeSystem
from tools.cloud import compute_agent
from tools.cloud.compute_agent import agent as agents
from tools.cloud.compute_agent.job import (
    SHARED_BASELINES_PREFIX,
    BaselineSpec,
    JobSpec,
    VersionDirSpec,
    job_payload,
    listing_digest,
    out_prefix,
    shared_baseline_prefix,
)
from tools.cloud.compute_agent.store import StoreError, file_sha256
from tools.cloud.compute_agent.upload import upload_other_outputs, upload_runs
from tools.ops.run_experiment import EXIT_TIMED_OUT

JOB = "card-run-v1-a1"
SNAP = "5" * 64
RUN = "7" * 64
VD = "runs/experiments/exp_a/v1/"

FAKE_COMMAND = r"""
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
out = Path(args[args.index("--out") + 1])
mode = os.environ.get("FAKE_MODE", "ok")
Path(os.environ["FAKE_ENV_DUMP"]).write_text(json.dumps(
    {k: v for k, v in os.environ.items() if k.startswith("AWS_")}
))
print("console output that must not be uploaded")
if mode == "locked":
    sys.exit(10)  # 元の版のロックの拒否（`odyssey-fx` の終了コード 10）。何も書かずに終わる
run = out / "runs" / "7777777777777777777777777777777777777777777777777777777777777777"
if mode == "failed_unit":
    # 確定単位の検査に落ちた run: 失敗診断だけを残して例外で終わる（D06 §4.4）
    run.mkdir(parents=True)
    (run / "failed_unit.001.json").write_text("{}")
    sys.exit(1)
(run / "tables").mkdir(parents=True, exist_ok=True)
(run / "tables" / "trades.csv").write_text("t")
vd = out / "runs" / "experiments" / "exp_a" / "v1"
vd.mkdir(parents=True, exist_ok=True)
(vd / "search").mkdir(exist_ok=True)
(vd / "search" / "ledger_execution.json").write_text("{}")
if mode == "ledger":
    Path("research").mkdir(exist_ok=True)
    with open("research/trial_ledger.jsonl", "a") as handle:
        handle.write("{}\n")
if mode == "sleep":
    time.sleep(120)
if mode == "link_vd":
    (vd / "link.json").symlink_to(vd / "search" / "ledger_execution.json")
if mode == "link_run":
    (run / "tables" / "link.csv").symlink_to(run / "tables" / "trades.csv")
if mode == "write_shared":
    # 共有の写しの置き場の下に書く（ふつうは起きない。上げずに黙って飛ばされる。仮置き A3a-18）
    shared = out / "runs" / "shared-baselines" / "baseline_x" / ("d" * 64)
    shared_run = shared / "runs" / ("8" * 64)
    shared_run.mkdir(parents=True, exist_ok=True)
    (shared_run / "manifest.json").write_text("{}")
    shared_vd = shared / "runs" / "experiments" / "baseline_x" / "v1"
    shared_vd.mkdir(parents=True, exist_ok=True)
    (shared_vd / "experiment_outcome.json").write_text("{}")
    (shared_vd / "link.json").symlink_to(shared_vd / "experiment_outcome.json")
(run / "manifest.json").write_text(json.dumps({"run_id": "x", "git_commit": "c"}))
if mode != "incomplete":
    (run / "result.json").write_text(json.dumps({"status": "completed"}))
(vd / "experiment_outcome.json").write_text("{}")
if args[1] == "reproduce":
    # 再現のコマンドは、版のディレクトリの外の `runs/reproductions/<実験>/v1/` に照合の報告を書き、
    # 版のディレクトリには空の実行中の印を足しうる（D37 §5.3.8 (2) の 4）。
    (vd / "execution.lock").write_text("")
    reproduction = out / "runs" / "reproductions" / "exp_a" / "v1"
    reproduction.mkdir(parents=True, exist_ok=True)
    (reproduction / "reproduction.json").write_text(json.dumps({"matched": True}))
sys.exit(3 if mode == "fail" else 0)
"""


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


class Setup:
    def __init__(
        self,
        tmp_path: Path,
        *,
        kind: str = "run",
        ledger_profile: str | None = None,
        experiment: str = "id: exp_a\nversion: 1\n",
    ):
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        (self.repo / "configs" / "ledger").mkdir(parents=True)
        if ledger_profile is not None:
            (self.repo / "configs" / "ledger" / "trial_ledger_store.yaml").write_text(
                "schema_version: 1\nstore: s3\ns3:\n"
                f"  bucket: odyssey-ledger-test\n  profile: {ledger_profile}\n",
                encoding="utf-8",
            )
        else:
            (self.repo / "configs" / "ledger" / "trial_ledger_store.yaml").write_text(
                "schema_version: 1\nstore: local\ns3: null\n", encoding="utf-8"
            )
        (self.repo / "configs" / "experiments").mkdir()
        (self.repo / "configs" / "experiments" / "exp_a.yaml").write_text(
            experiment, encoding="utf-8"
        )
        (self.repo / "research").mkdir()
        (self.repo / "research" / "trial_ledger.jsonl").write_text("", encoding="utf-8")
        _git(self.repo, "init", "-q")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "init")
        self.commit = _git(self.repo, "rev-parse", "HEAD")
        self.script = tmp_path / "fake_odyssey.py"
        self.script.write_text(FAKE_COMMAND, encoding="utf-8")
        self.env_dump = tmp_path / "env.json"
        self.store = FakeObjectStore()
        self.system = FakeSystem()
        self.store.seed(f"data/snapshots/{SNAP}/manifest.json", b"{}")
        self.store.seed(f"data/snapshots/{SNAP}/USDJPY/part.parquet", b"bars")
        self.store.seed(VD + "launch.json", b'{"job": 1}')
        self.kind = kind
        #: コマンドが終わった後・反映の前に呼ぶ口（テストの割り込み。時間の記録を書くときに呼ぶ）。
        self.after_command: Any = None

    def spec(self, **changes: Any) -> JobSpec:
        sha = file_sha256_bytes(b'{"job": 1}')
        values: dict[str, Any] = {
            "job_id": JOB,
            "kind": self.kind,
            "commit": self.commit,
            "argv": (
                "experiment",
                self.kind,
                "--out",
                "{out}",
                "--snapshots",
                "{snapshots}",
                "--repo-root",
                "{repo}",
            ),
            "output_prefix": "",
            "version_dir": VersionDirSpec("exp_a", 1, listing_digest({"launch.json": sha})),
            "snapshots": (SNAP,),
            "swap_tables": (),
            "runs": (),
            "experiment_bindings": False,
            "time_limit_seconds": 3600,
            "charts": False,
            "disk_gib": 60,
        }
        values.update(changes)
        return JobSpec(**values)

    def put_job(self, spec: JobSpec) -> None:
        self.store.seed(f"jobs/{JOB}/job.json", json.dumps(job_payload(spec)).encode())

    def agent(
        self,
        *,
        mode: str = "ok",
        environ: dict[str, str] | None = None,
        ledger_store: agents.LedgerStoreFactory | None = None,
    ) -> agents.Agent:
        def rss() -> int:
            if self.after_command is not None:
                self.after_command()
            return 123456

        env = {
            "PATH": "/usr/bin:/bin",
            "FAKE_MODE": mode,
            "FAKE_ENV_DUMP": str(self.env_dump),
            "AWS_ACCESS_KEY_ID": "must-not-pass",
            "AWS_PROFILE": "must-not-pass",
            **(environ or {}),
        }
        return agents.Agent(
            job_id=JOB,
            store=self.store,
            system=self.system,
            paths=agents.AgentPaths(repo=self.repo, work=self.tmp / "work"),
            odyssey=(sys.executable, str(self.script)),
            environ=env,
            rss=rss,
            ledger_store=ledger_store,
        )

    def done(self) -> dict[str, Any]:
        payload: dict[str, Any] = json.loads(self.store.text(f"jobs/{JOB}/done.json"))
        return payload


def file_sha256_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def test_success_markers_order_and_reflection(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec())
    assert s.agent().run() == agents.EXIT_DONE
    written = s.store.written()
    assert written[0] == f"jobs/{JOB}/started.json"
    done_at = written.index(f"jobs/{JOB}/done.json")
    assert all(key.startswith(f"jobs/{JOB}/staging/") for key in written[done_at + 1 :]), (
        "done.json の後は staging の片付けだけ"
    )
    assert s.store.keys(f"jobs/{JOB}/staging/") == []
    # run の詳細（manifest.json を最後に）と版のディレクトリ
    runs = [key for key in written[:done_at] if key.startswith(f"runs/{RUN}/")]
    assert runs[-1] == f"runs/{RUN}/manifest.json"
    assert s.store.text(VD + "exit_code.txt") == "0\n"
    assert "123456 maximum resident set size" in s.store.text(VD + "time.log")
    assert VD + "started_at_utc.txt" in s.store.objects
    assert VD + "search/ledger_execution.json" in s.store.objects
    vd_writes = [key for key in written if key.startswith(VD)]
    assert vd_writes[-2:] == [VD + "experiment_outcome.json", VD + "exit_code.txt"]
    assert not any(key.endswith("console.log") for key in s.store.objects)
    done = s.done()
    assert done["exit_code"] == 0 and done["timed_out"] is False
    assert done["conflicts"] == [] and done["charts_exit_code"] is None
    assert done["local_trial_ledger_changed"] is False
    assert done["status"] == "ok" and done["failures"] == [] and done["incomplete_runs"] == []
    assert done["s3_trial_ledger"]["state"] == agents.LEDGER_LOCAL_STORE
    started = json.loads(s.store.text(f"jobs/{JOB}/started.json"))
    assert started["instance_type"] == "m7i.xlarge" and len(started["distributions_sha256"]) == 64
    # 電源を切る予約の置き直し（上限 1 時間 ＋ 図の段の枠 30 分 ＋ 上げ込み 1 時間 ＋ 10 分）。
    # 図の段は止めたが、枠の長さは変えない（D41 の仮置き 20）。
    assert s.system.shutdowns == [agents.shutdown_minutes(3600)] == [160]
    assert agents.CHARTS_WINDOW_SECONDS == 30 * 60
    # 図の段は実行されない（D41 §5 の 3・4）: 版のディレクトリに図を置かない。
    assert not any("/charts/" in key for key in s.store.objects)


@pytest.mark.parametrize("charts", [False, True])
def test_the_chart_field_is_accepted_but_no_chart_is_made(tmp_path: Path, charts: bool) -> None:
    """仕事の書式の `charts` は互換のために受け取る。真（前に書いた仕事の書式）でも図を作らない
    （D41 §5 の 4、D41-5 (a)）。"""
    s = Setup(tmp_path)
    s.put_job(s.spec(charts=charts))
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert done["status"] == "ok" and done["charts_exit_code"] is None
    assert not any("/charts/" in key for key in s.store.objects)
    assert not (
        tmp_path / "work" / "out" / "runs" / "experiments" / "exp_a" / "v1" / "charts"
    ).exists()


def test_command_failure_is_reflected(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec())
    assert s.agent(mode="fail").run() == agents.EXIT_DONE
    assert s.done()["exit_code"] == 3
    assert s.store.text(VD + "exit_code.txt") == "3\n"


def test_time_limit_terminates_and_reflects_version_dir_only(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec(time_limit_seconds=60))
    assert s.agent(mode="sleep").run() == agents.EXIT_DONE
    done = s.done()
    assert done["timed_out"] is True and done["exit_code"] == EXIT_TIMED_OUT == 124
    assert s.store.keys("runs/" + RUN) == []  # run の詳細は上げない（仮置き 47）
    assert s.store.text(VD + "exit_code.txt") == "124\n"
    assert VD + "time.log" in s.store.objects


_CHILD_IGNORING_SIGTERM = r"""
import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open(sys.argv[1] + ".tmp", "w") as handle:
    handle.write(str(os.getpid()))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(120)
"""

_LEADER = r"""
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]])
time.sleep(120)
"""


def _wait_real(condition: Any, seconds: float = 20.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_time_limit_kills_group_members_that_outlive_the_leader(tmp_path: Path) -> None:
    """先頭が SIGTERM で先に終わっても、残った子を猶予の後に強制終了する。

    PR #324 の Codex の 3 巡目の指摘（D37 §5.5）。
    """
    ready = tmp_path / "child.pid"
    process = subprocess.Popen(
        [sys.executable, "-c", _LEADER, _CHILD_IGNORING_SIGTERM, str(ready)], process_group=0
    )
    try:
        assert _wait_real(ready.exists)
        child = int(ready.read_text(encoding="utf-8"))
        system = FakeSystem()
        agents.Agent._terminate(cast(agents.Agent, SimpleNamespace(system=system)), process)
        assert process.returncode == -signal.SIGTERM  # 先頭は SIGTERM で終わった
        assert system.clock >= agents.TERMINATE_GRACE_SECONDS  # 子が残るので猶予を待った
        assert _wait_real(lambda: not _alive(child))  # 猶予の後に SIGKILL で消えた
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("commit", "コミット"),
        ("digest", "一覧のダイジェスト"),
        ("snapshot", "snapshot"),
        ("deadline", "準備の枠"),
        ("no_job", "仕事の書式"),
        ("bad_job", "仕事の書式が成り立たない"),
    ],
)
def test_prepare_failures(tmp_path: Path, change: str, reason: str) -> None:
    s = Setup(tmp_path)
    spec = s.spec()
    if change == "commit":
        spec = s.spec(commit="0" * 40)
    elif change == "digest":
        spec = s.spec(version_dir=VersionDirSpec("exp_a", 1, "0" * 64))
    elif change == "snapshot":
        spec = s.spec(snapshots=("6" * 64,))
    if change == "bad_job":
        s.store.seed(f"jobs/{JOB}/job.json", b"{}")
    elif change != "no_job":
        s.put_job(spec)
    if change == "deadline":
        s.system.clock = agents.PREPARE_SECONDS + 1
    assert s.agent().run() == agents.EXIT_PREPARE_FAILED
    failed = json.loads(s.store.text(f"jobs/{JOB}/prepare_failed.json"))
    assert reason in failed["reason"]
    assert f"jobs/{JOB}/started.json" in s.store.objects
    assert f"jobs/{JOB}/done.json" not in s.store.objects
    assert s.system.shutdowns == []


def test_no_started_marker_when_store_unreachable(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec())
    s.store.fail["put"] = 1
    assert s.agent().run() == agents.EXIT_NO_MARKER
    assert f"jobs/{JOB}/started.json" not in s.store.objects


def test_reflection_retries_then_succeeds(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec())
    s.store.fail["copy"] = 2
    assert s.agent().run() == agents.EXIT_DONE
    assert f"runs/{RUN}/manifest.json" in s.store.objects
    assert s.done()["conflicts"] == []


def test_reflection_gives_up_after_one_hour(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec())
    s.store.fail["copy"] = 10**6
    start = s.system.clock
    assert s.agent().run() == agents.EXIT_REFLECT_GAVE_UP
    assert f"jobs/{JOB}/done.json" not in s.store.objects
    assert s.system.clock - start <= agents.UPLOAD_SECONDS + 10


def test_version_dir_conflict_keeps_canonical_and_parks_working_copy(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec())
    s.after_command = lambda: s.store.seed(VD + "launch.json", b'{"someone": "else"}')
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert [c["kind"] for c in done["conflicts"]] == ["VERSION_DIR_CONFLICT"]
    assert VD + "exit_code.txt" not in s.store.objects
    assert f"jobs/{JOB}/version_dir/exit_code.txt" in s.store.objects
    assert f"jobs/{JOB}/version_dir/console.log" not in s.store.objects


def test_report_job_reflects_nothing_and_keeps_records(tmp_path: Path) -> None:
    s = Setup(tmp_path, kind="report")
    s.put_job(s.spec())
    assert s.agent().run() == agents.EXIT_DONE
    assert s.store.keys("runs/") == [VD + "launch.json"]
    assert s.store.text(f"jobs/{JOB}/records/exit_code.txt") == "0\n"
    assert f"jobs/{JOB}/records/console.log" not in s.store.objects


#: Voyager Research Engine が正本の版のディレクトリに書く分析メモ（D37 §5.3.8。
#: 仕事の途中に足される）。
MEMO = VD + "analysis/analysis_memo.md"
#: 再現の仕事の前からある `done.json` の項目と並び（計算・審査・レポートの仕事は今もこのまま）。
DONE_KEYS: tuple[str, ...] = (
    "job_id",
    "kind",
    "status",
    "failures",
    "exit_code",
    "timed_out",
    "time_limit_seconds",
    "charts_exit_code",
    "reflected",
    "conflicts",
    "incomplete_runs",
    "local_trial_ledger_changed",
    "s3_trial_ledger",
    "finished_at_utc",
)
#: 再現の仕事の `done.json` の並び（「版のディレクトリへの反映を飛ばした」印が 1 つ増える）。
REPRODUCE_DONE_KEYS: tuple[str, ...] = (
    *DONE_KEYS[: DONE_KEYS.index("reflected") + 1],
    agents.VERSION_DIR_SKIPPED,
    *DONE_KEYS[DONE_KEYS.index("reflected") + 1 :],
)


def test_reproduce_job_skips_version_dir_reflection_but_uploads_outputs(tmp_path: Path) -> None:
    """再現の仕事は版のディレクトリを反映しない（記録との比べもしない）。

    仕事の途中に正本へ分析メモが足されても食い違いにならず、正本は変えない。run の詳細と再現の
    出力（照合の報告）は今までどおり上げる（人間の決定 2026-12-14。D37 §5.3.8 の決定 1。
    issue #386 の止まり）。
    """
    s = Setup(tmp_path, kind="reproduce")
    s.put_job(s.spec())
    s.after_command = lambda: s.store.seed(MEMO, b"memo")
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert done["kind"] == "reproduce" and done["status"] == "ok"
    assert done["conflicts"] == [] and done["failures"] == []
    assert done["exit_code"] == 0 and done["timed_out"] is False
    # 「版のディレクトリへの反映を飛ばした」印（人間の決定 2026-12-14。D37 §5.3.8 (8) の点 6）
    assert tuple(done) == REPRODUCE_DONE_KEYS and done[agents.VERSION_DIR_SKIPPED] is True
    # 正本の版のディレクトリは、取ってきた時点の物と、途中で足された分析メモだけ
    assert s.store.keys(VD) == sorted([VD + "launch.json", MEMO])
    assert s.store.text(MEMO) == "memo"
    assert not any(key.startswith(VD) for key in s.store.written())
    assert f"jobs/{JOB}/reflect_plan.json" not in s.store.objects
    assert s.store.keys(f"jobs/{JOB}/version_dir/") == []
    # run の詳細と再現の出力は上げる
    assert f"runs/{RUN}/manifest.json" in s.store.objects
    assert json.loads(s.store.text("runs/reproductions/exp_a/v1/reproduction.json")) == {
        "matched": True
    }
    assert done["reflected"]["objects"] > 0
    # 印は仕事の記録の保存先（今までどおり）
    assert s.store.text(f"jobs/{JOB}/records/exit_code.txt") == "0\n"


@pytest.mark.parametrize("kind", ["run", "review"])
def test_run_and_review_jobs_still_stop_on_version_dir_change(tmp_path: Path, kind: str) -> None:
    """計算と審査の仕事は、今までどおり版のディレクトリを反映し、正本が途中で変われば食い違う。"""
    s = Setup(tmp_path, kind=kind)
    s.put_job(s.spec())
    s.after_command = lambda: s.store.seed(MEMO, b"memo")
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert [c["kind"] for c in done["conflicts"]] == ["VERSION_DIR_CONFLICT"]
    assert tuple(done) == DONE_KEYS  # 飛ばした印は無い（`done.json` の項目は今のまま）
    assert s.store.keys(VD) == sorted([VD + "launch.json", MEMO])  # 正本は変えない
    assert f"jobs/{JOB}/version_dir/experiment_outcome.json" in s.store.objects
    assert f"runs/{RUN}/manifest.json" in s.store.objects


def test_report_job_still_reflects_nothing_when_version_dir_changes(tmp_path: Path) -> None:
    """関門のレポートの仕事は今のまま（何も反映せず、食い違いにもならない。仮置き 64）。"""
    s = Setup(tmp_path, kind="report")
    s.put_job(s.spec())
    s.after_command = lambda: s.store.seed(MEMO, b"memo")
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert done["conflicts"] == [] and done["status"] == "ok"
    assert tuple(done) == DONE_KEYS  # 飛ばした印は無い（`done.json` の項目は今のまま）
    assert done["reflected"] == {"objects": 0, "bytes": 0}
    assert s.store.keys("runs/") == sorted([VD + "launch.json", MEMO])
    assert not any(key.startswith("runs/") for key in s.store.written())


@pytest.mark.parametrize(
    ("mode", "time_limit", "exit_code", "timed_out"),
    [
        ("fail", 3600, 3, False),  # 再現のコマンドの失敗（不一致など）
        ("locked", 3600, 10, False),  # 元の版のロックの拒否
        ("sleep", 60, EXIT_TIMED_OUT, True),  # 時間の上限
    ],
)
def test_reproduce_job_endings_keep_done_marks_and_never_touch_version_dir(
    tmp_path: Path, mode: str, time_limit: int, exit_code: int, timed_out: bool
) -> None:
    """再現の仕事の終わり方ごとに、`done.json` の終了コード・時間切れ・結末・食い違いの出方は
    今までどおりで、版のディレクトリには何も書かない（時間の上限でも。人間の決定 2026-12-14）。
    """
    s = Setup(tmp_path, kind="reproduce")
    s.put_job(s.spec(time_limit_seconds=time_limit))
    s.after_command = lambda: s.store.seed(MEMO, b"memo")
    assert s.agent(mode=mode).run() == agents.EXIT_DONE
    done = s.done()
    assert tuple(done) == REPRODUCE_DONE_KEYS and done[agents.VERSION_DIR_SKIPPED] is True
    assert done["exit_code"] == exit_code and done["timed_out"] is timed_out
    assert done["status"] == "ok" and done["failures"] == [] and done["conflicts"] == []
    assert s.store.keys(VD) == sorted([VD + "launch.json", MEMO])
    assert not any(key.startswith(VD) for key in s.store.written())
    assert f"jobs/{JOB}/reflect_plan.json" not in s.store.objects
    assert s.store.keys(f"jobs/{JOB}/version_dir/") == []
    assert s.store.text(f"jobs/{JOB}/records/exit_code.txt") == f"{exit_code}\n"
    if timed_out:
        # 時間の上限のときは run の詳細もほかの成果物も上げない（仮置き 47 のまま）
        assert done["reflected"] == {"objects": 0, "bytes": 0}
        assert not any(key.startswith("runs/") for key in s.store.written())
    elif mode == "fail":
        # コマンドが失敗しても、書き終わった run の詳細と再現の出力は今までどおり上げる
        assert f"runs/{RUN}/manifest.json" in s.store.objects
        assert "runs/reproductions/exp_a/v1/reproduction.json" in s.store.objects
    else:
        # ロックの拒否では何も作られないので、上げる物も無い
        assert not any(key.startswith("runs/") for key in s.store.written())


@pytest.mark.parametrize("kind", ["reproduce", "run"])
def test_timed_out_job_with_changed_version_dir(tmp_path: Path, kind: str) -> None:
    """版のディレクトリが途中で変わり、かつ時間の上限で終わったとき。

    再現の仕事は食い違いの欄が空のまま時間切れとして終わる（人間の決定 2026-12-14。PR #405 の
    仮置き 1）。計算の仕事は今までどおり版のディレクトリを反映しようとして食い違う（仮置き 47）。
    """
    s = Setup(tmp_path, kind=kind)
    s.put_job(s.spec(time_limit_seconds=60))
    s.after_command = lambda: s.store.seed(MEMO, b"memo")
    assert s.agent(mode="sleep").run() == agents.EXIT_DONE
    done = s.done()
    assert done["timed_out"] is True and done["exit_code"] == EXIT_TIMED_OUT
    assert done["status"] == "ok"
    assert s.store.keys(VD) == sorted([VD + "launch.json", MEMO])  # どちらも正本は変えない
    if kind == "reproduce":
        assert done["conflicts"] == [] and done[agents.VERSION_DIR_SKIPPED] is True
    else:
        assert [c["kind"] for c in done["conflicts"]] == ["VERSION_DIR_CONFLICT"]
        assert tuple(done) == DONE_KEYS


@pytest.mark.parametrize("changed", [False, True], ids=["same_version_dir", "changed_version_dir"])
@pytest.mark.parametrize("kind", ["run", "review"])
def test_timed_out_run_and_review_jobs_have_no_skip_mark(
    tmp_path: Path, kind: str, changed: bool
) -> None:
    """時間の上限で終わった計算・審査の仕事の `done.json` に「版のディレクトリへの反映を飛ばした」
    印は無く、項目と並びは前のまま（印を書くのは再現の仕事だけ。PR #405 の持ち越し 2）。"""
    s = Setup(tmp_path, kind=kind)
    s.put_job(s.spec(time_limit_seconds=60))
    if changed:
        s.after_command = lambda: s.store.seed(MEMO, b"memo")
    assert s.agent(mode="sleep").run() == agents.EXIT_DONE
    done = s.done()
    assert done["kind"] == kind
    assert done["timed_out"] is True and done["exit_code"] == EXIT_TIMED_OUT
    assert agents.VERSION_DIR_SKIPPED not in done
    assert tuple(done) == DONE_KEYS


def test_reproduce_job_does_not_report_links_in_version_dir(tmp_path: Path) -> None:
    """再現の仕事は版のディレクトリを反映しないので、その中のリンクなどは `failures` に載らない
    （人間の決定 2026-12-14。PR #405 の仮置き 2）。計算の仕事では失敗になる（上のテスト）。
    """
    s = Setup(tmp_path, kind="reproduce")
    s.put_job(s.spec())
    assert s.agent(mode="link_vd").run() == agents.EXIT_DONE
    done = s.done()
    assert done["status"] == "ok" and done["failures"] == [] and done["conflicts"] == []
    assert done[agents.VERSION_DIR_SKIPPED] is True
    assert s.store.keys(VD) == [VD + "launch.json"]
    assert s.store.keys(f"jobs/{JOB}/version_dir/") == []
    assert "runs/reproductions/exp_a/v1/reproduction.json" in s.store.objects


def test_out_prefix_job_never_touches_canonical_places(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    prefix = out_prefix(JOB)
    s.store.objects.pop(VD + "launch.json")
    s.put_job(
        s.spec(output_prefix=prefix, version_dir=VersionDirSpec("exp_a", 1, listing_digest({})))
    )
    assert s.agent().run() == agents.EXIT_DONE
    assert [key for key in s.store.keys() if key.startswith("runs/")] == []
    assert f"{prefix}runs/{RUN}/manifest.json" in s.store.objects
    assert f"{prefix}{VD}exit_code.txt" in s.store.objects


def test_local_ledger_change_is_copied_and_flagged(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec())
    assert s.agent(mode="ledger").run() == agents.EXIT_DONE
    assert s.done()["local_trial_ledger_changed"] is True
    assert s.store.text(f"jobs/{JOB}/local_trial_ledger.jsonl") == "{}\n"


def test_command_gets_no_keys_and_a_keyless_ledger_profile(tmp_path: Path) -> None:
    s = Setup(tmp_path, ledger_profile="odyssey-runner")
    s.put_job(s.spec())
    assert s.agent().run() == agents.EXIT_DONE
    env = json.loads(s.env_dump.read_text())
    assert "AWS_ACCESS_KEY_ID" not in env and "AWS_PROFILE" not in env
    config = Path(env["AWS_CONFIG_FILE"])
    assert config.read_text() == "[profile odyssey-runner]\nregion = ap-northeast-1\n"
    assert Path(env["AWS_SHARED_CREDENTIALS_FILE"]).read_text() == ""
    # botocore はこのプロファイルを見つけ、鍵が無いので計算機の役割（IMDS）まで順に探す。
    session = botocore.session.Session(profile="odyssey-runner")
    session.set_config_variable("config_file", str(config))
    session.set_config_variable("credentials_file", env["AWS_SHARED_CREDENTIALS_FILE"])
    assert session.get_scoped_config() == {"region": "ap-northeast-1"}
    resolver = botocore.credentials.create_credential_resolver(session)
    methods = [provider.METHOD for provider in resolver.providers]
    assert "iam-role" in methods and "env" not in methods


# --- 人間の決定 2026-12-07（D37 §5.2.1 の 12・16・19 と、識別子の分け方） ---------------------


def test_shutdown_reschedule_failure_is_a_prepare_failure(tmp_path: Path) -> None:
    """予約を置き直せなければ、コマンドを実行せずに準備の失敗で終わる（D37 §5.2.1 の 19）。"""
    s = Setup(tmp_path)
    s.put_job(s.spec())
    s.system.fail_shutdown = True
    assert s.agent().run() == agents.EXIT_PREPARE_FAILED
    failed = json.loads(s.store.text(f"jobs/{JOB}/prepare_failed.json"))
    assert "電源を切る予約" in failed["reason"]
    assert not s.env_dump.exists()  # コマンドは実行されていない
    assert f"jobs/{JOB}/done.json" not in s.store.objects
    assert [key for key in s.store.keys("runs/") if key != VD + "launch.json"] == []


def test_a_failed_commit_unit_is_the_command_failure_and_its_diagnostics_stay(
    tmp_path: Path,
) -> None:
    """失敗診断は仕事の保存先にだけ残し、終わり方は今までどおりコマンドの失敗（D06 §4.4）。"""
    s = Setup(tmp_path)
    s.put_job(s.spec())
    assert s.agent(mode="failed_unit").run() == agents.EXIT_DONE
    done = s.done()
    assert (done["status"], done["exit_code"]) == ("ok", 1)
    assert done["failures"] == [] and done["incomplete_runs"] == []
    assert s.store.keys(f"runs/{RUN}/") == []
    assert s.store.keys(f"jobs/{JOB}/failed_units/") == [
        f"jobs/{JOB}/failed_units/runs/{RUN}/failed_unit.001.json"
    ]
    # 本当の保存先が、版のディレクトリと一緒に反映される `time.log` から分かる。
    time_log = s.store.text(VD + "time.log")
    assert f"jobs/{JOB}/failed_units/runs/{RUN}/failed_unit.001.json" in time_log
    assert "maximum resident set size" in time_log


def test_incomplete_run_marks_done_as_failed(tmp_path: Path) -> None:
    """書き終わっていない run があれば、反映した上で失敗として終わる（D37 §5.2.1 の 16）。"""
    s = Setup(tmp_path)
    s.put_job(s.spec())
    assert s.agent(mode="incomplete").run() == agents.EXIT_FAILED
    done = s.done()
    assert done["status"] == "failed" and done["exit_code"] == 0
    assert done["incomplete_runs"] == [f"runs/{RUN}/"]
    assert [(f["kind"], f["path"]) for f in done["failures"]] == [
        (agents.FAILURE_INCOMPLETE_RUN, f"runs/{RUN}/")
    ]
    assert done["conflicts"] == []
    assert s.store.keys(f"runs/{RUN}/") == []  # 書きかけの run は上げない
    # 完成した物（版のディレクトリ）は、コマンドが失敗したときと同じく反映する
    assert s.store.text(VD + "exit_code.txt") == "0\n"
    assert s.store.keys(f"jobs/{JOB}/staging/") == []


@pytest.mark.parametrize("mode", ["ok", "fail", "incomplete", "link_run", "sleep", "conflict"])
def test_the_plan_carries_the_same_result_as_the_done_mark(tmp_path: Path, mode: str) -> None:
    """反映の計画に書く結果は、その後に書く `done.json` と同じ（D37 §5.3.3 の 2027-01-01 の注記）。
    `done.json` の前に計算機が消えたとき、Voyager Research Engine はこの結果を採る。"""
    s = Setup(tmp_path)
    s.put_job(s.spec(time_limit_seconds=60) if mode == "sleep" else s.spec())
    if mode == "conflict":  # 同じ run の、別の結果の完成済みの詳細が正本にある
        s.store.seed(f"runs/{RUN}/manifest.json", b"{}")
    s.agent(mode="ok" if mode == "conflict" else mode).run()
    done = s.done()
    result = json.loads(s.store.text(f"jobs/{JOB}/reflect_plan.json"))["result"]

    def marks(data: dict[str, Any]) -> tuple[Any, ...]:
        kinds = [sorted({item["kind"] for item in data[key]}) for key in ("failures", "conflicts")]
        return (data["status"], data["exit_code"], data["timed_out"], *kinds)

    assert marks(result) == marks(done)
    assert (done["status"] == "failed") is (mode in {"incomplete", "link_run"})
    assert done["timed_out"] is (mode == "sleep")
    assert marks(done)[-1] == (["RUN_ARTIFACT_CONFLICT"] if mode == "conflict" else [])
    # 種類だけを書く（場所と説明は書かない）。
    assert all(set(item) == {"kind"} for item in [*result["failures"], *result["conflicts"]])


@pytest.mark.parametrize(
    ("mode", "path"), [("link_vd", "runs/experiments/exp_a/v1"), ("link_run", f"runs/{RUN}/")]
)
def test_links_are_failures_not_conflicts(tmp_path: Path, mode: str, path: str) -> None:
    """リンクなどは正本との食い違いの識別子にせず、上げきれない物（失敗）として書く。"""
    s = Setup(tmp_path)
    s.put_job(s.spec())
    assert s.agent(mode=mode).run() == agents.EXIT_FAILED
    done = s.done()
    assert done["status"] == "failed" and done["conflicts"] == []
    failures = done["failures"]
    assert [(f["kind"], f["path"]) for f in failures] == [(agents.FAILURE_UNSUPPORTED_FILE, path)]
    assert "リンク" in failures[0]["detail"] or "ふつうのファイル" in failures[0]["detail"]
    if mode == "link_vd":
        assert VD + "exit_code.txt" not in s.store.objects  # 正本は変えない
        assert f"jobs/{JOB}/version_dir/exit_code.txt" in s.store.objects


LEDGER_BUCKET = "odyssey-ledger-test"
LEDGER_KEY = "trial_ledger.jsonl"


def _ledger_factory(ledger: FakeObjectStore, seen: list[str]) -> agents.LedgerStoreFactory:
    def factory(bucket: str) -> FakeObjectStore:
        seen.append(bucket)
        return ledger

    return factory


@pytest.mark.parametrize("present", [True, False])
def test_s3_ledger_unchanged_is_recorded(tmp_path: Path, present: bool) -> None:
    """宣言が S3 のとき、台帳の物の前後を比べて記録する（D37 §5.2.1 の 12）。"""
    s = Setup(tmp_path, ledger_profile="odyssey-runner")
    s.put_job(s.spec())
    ledger, seen = FakeObjectStore(), list[str]()
    if present:
        ledger.seed(LEDGER_KEY, b"line\n")
    assert s.agent(ledger_store=_ledger_factory(ledger, seen)).run() == agents.EXIT_DONE
    assert s.done()["s3_trial_ledger"]["state"] == agents.LEDGER_UNCHANGED
    assert seen == [LEDGER_BUCKET, LEDGER_BUCKET]
    assert [op for op, key in ledger.calls] == ["head", "head"]  # 読むだけ


def test_s3_ledger_change_is_recorded_but_not_a_failure(tmp_path: Path) -> None:
    s = Setup(tmp_path, ledger_profile="odyssey-runner")
    s.put_job(s.spec())
    ledger: FakeObjectStore = FakeObjectStore()
    ledger.seed(LEDGER_KEY, b"line\n")
    s.after_command = lambda: ledger.seed(LEDGER_KEY, b"line\nline\n")  # コマンドの間に書かれた
    assert s.agent(ledger_store=_ledger_factory(ledger, [])).run() == agents.EXIT_DONE
    done = s.done()
    assert done["s3_trial_ledger"]["state"] == agents.LEDGER_CHANGED
    assert done["status"] == "ok"


@pytest.mark.parametrize("when", ["before", "after", "no_reader"])
def test_s3_ledger_unreadable_is_unverified_not_unchanged(tmp_path: Path, when: str) -> None:
    """読めなかったときは「確かめられなかった」と書き、「変化なし」にしない。失敗にもしない。"""
    s = Setup(tmp_path, ledger_profile="odyssey-runner")
    s.put_job(s.spec())
    ledger: FakeObjectStore = FakeObjectStore()
    ledger.seed(LEDGER_KEY, b"line\n")
    factory = None if when == "no_reader" else _ledger_factory(ledger, [])
    if when == "before":
        ledger.fail["head"] = 1
    elif when == "after":
        s.after_command = lambda: ledger.fail.update({"head": 1})
    assert s.agent(ledger_store=factory).run() == agents.EXIT_DONE
    done = s.done()
    assert done["s3_trial_ledger"]["state"] == agents.LEDGER_UNVERIFIED
    assert ("前" if when != "after" else "後") in done["s3_trial_ledger"]["detail"]
    assert done["status"] == "ok"


def test_local_ledger_declaration_never_reads_s3(tmp_path: Path) -> None:
    """台帳がまだ手元のファイルの間は S3 を読まず、壊れない（D37 §5.2.1 の 12）。"""
    s = Setup(tmp_path)
    s.put_job(s.spec())
    ledger, seen = FakeObjectStore(), list[str]()
    assert s.agent(ledger_store=_ledger_factory(ledger, seen)).run() == agents.EXIT_DONE
    assert s.done()["s3_trial_ledger"]["state"] == agents.LEDGER_LOCAL_STORE
    assert seen == [] and ledger.calls == []


def test_shutdown_minutes_formula() -> None:
    assert agents.shutdown_minutes(0) == 100  # 図の段 30 分 ＋ 上げ込み 60 分 ＋ 10 分
    assert agents.shutdown_minutes(61) == 102  # 秒は分に切り上げ


def test_main_refuses_bad_job_id_without_touching_the_machine() -> None:
    assert compute_agent.main(["--job-id", "bad id"]) == agents.EXIT_NO_MARKER


@pytest.mark.parametrize("tags", [{}, {agents.BUCKET_TAG: "Bad_Bucket"}])
def test_main_needs_the_bucket_tag(monkeypatch: pytest.MonkeyPatch, tags: dict[str, str]) -> None:
    from tools.cloud.compute_agent import system

    monkeypatch.setattr(system, "LinuxSystem", lambda: FakeSystem(tags=tags))
    assert compute_agent.main(["--job-id", JOB]) == agents.EXIT_NO_MARKER


def test_main_builds_the_agent_from_tags(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tools.cloud.compute_agent import store, system

    built: dict[str, Any] = {}
    monkeypatch.setattr(system, "LinuxSystem", lambda: FakeSystem(tags={agents.BUCKET_TAG: BUCKET}))
    monkeypatch.setattr(store, "aws_session", lambda profile: built.setdefault("profile", profile))
    monkeypatch.setattr(store, "s3_client", lambda session: "client")

    def fake_run(self: agents.Agent) -> int:
        built["bucket"] = self.store.bucket  # type: ignore[attr-defined]
        built["paths"] = self.paths
        assert self.ledger_store is not None
        built["ledger"] = self.ledger_store("odyssey-ledger-x").bucket  # type: ignore[attr-defined]
        return 0

    monkeypatch.setattr(agents.Agent, "run", fake_run)
    assert compute_agent.main(["--job-id", JOB, "--repo", str(tmp_path), "--work", "w"]) == 0
    assert built["profile"] is None and built["bucket"] == BUCKET
    assert built["paths"].repo == tmp_path.resolve()
    assert built["ledger"] == "odyssey-ledger-x"  # 台帳の保存先も同じ名乗りで読む（12）


def test_file_sha256_helper_matches(tmp_path: Path) -> None:
    path = tmp_path / "x"
    path.write_bytes(b'{"job": 1}')
    assert file_sha256(path) == file_sha256_bytes(b'{"job": 1}')


# --- 基準の実験を渡す（D45 第18節、人間の決定 2026-12-19） -----------------------------------

BASE = "base_trend"
BASE_VD = f"runs/experiments/{BASE}/v1/"
BASE_RUN = "9" * 64
#: 基準の実験の版のディレクトリの物（版のディレクトリからの相対の名前と中身）。
BASE_FILES: dict[str, bytes] = {
    "experiment_outcome.json": b'{"outcome": "base"}',
    "search/ledger_execution.json": b'{"binding": "base"}',
}
#: 基準の run の詳細の物（run の詳細からの相対の名前と中身）。
BASE_RUN_FILES: dict[str, bytes] = {
    "manifest.json": json.dumps({"run_id": "base", "git_commit": "c"}).encode(),
    "result.json": json.dumps({"status": "completed"}).encode(),
    "tables/trades.csv": b"base trades",
    "eval/" + "8" * 64 + "/evaluation.json": json.dumps({"result_digest": "d" * 64}).encode(),
}
#: 基準の実験の無い仕事の `done.json` の並びに `baseline` を 1 つ足した並び。
BASELINE_DONE_KEYS: tuple[str, ...] = (
    *DONE_KEYS[: DONE_KEYS.index("incomplete_runs") + 1],
    "baseline",
    *DONE_KEYS[DONE_KEYS.index("incomplete_runs") + 1 :],
)


def _base_digest() -> str:
    return listing_digest({name: file_sha256_bytes(data) for name, data in BASE_FILES.items()})


def _seed_baseline(s: Setup, source: str) -> None:
    for name, data in BASE_FILES.items():
        s.store.seed(source + BASE_VD + name, data)
    for name, data in BASE_RUN_FILES.items():
        s.store.seed(f"{source}runs/{BASE_RUN}/{name}", data)


def _baseline_spec(shared: bool, **changes: Any) -> BaselineSpec:
    digest = changes.pop("listing_digest", _base_digest())
    values: dict[str, Any] = {
        "experiment": BASE,
        "source_prefix": shared_baseline_prefix(BASE, _base_digest()) if shared else "",
        "listing_digest": digest,
        "runs": (BASE_RUN,),
    }
    values.update(changes)
    return BaselineSpec(**values)


def _baseline_writes(s: Setup) -> list[str]:
    """基準の実験の物を書いた操作（正本・staging・共有の写しのどこでも）。"""
    return [
        key
        for key in s.store.written()
        if BASE in key or BASE_RUN in key or key.startswith("runs/shared-baselines/")
    ]


def _out(tmp_path: Path) -> Path:
    return tmp_path / "work" / "out"


@pytest.mark.parametrize("shared", [False, True], ids=["canonical", "shared_copy"])
def test_baseline_is_delivered_and_never_uploaded(tmp_path: Path, shared: bool) -> None:
    """基準の実験を取ってきて成果物の基点の下に置き、手順 7 では何も上げない。カードの版の
    ディレクトリと run の詳細の反映は今までどおり。"""
    s = Setup(tmp_path)
    source = shared_baseline_prefix(BASE, _base_digest()) if shared else ""
    _seed_baseline(s, source)
    if shared:
        # 束縛の記録は正本にもある（探索の束縛の記録の取得で同じ名前に先に置かれる）
        s.store.seed(BASE_VD + "search/ledger_execution.json", b'{"binding": "canonical"}')
    s.put_job(s.spec(experiment_bindings=True, baseline=_baseline_spec(shared)))
    before = dict(s.store.objects)
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert done["status"] == "ok" and done["failures"] == [] and done["conflicts"] == []
    assert done["baseline"] == {"experiment": BASE, "state": "delivered", "detail": ""}
    assert tuple(done) == BASELINE_DONE_KEYS
    out = _out(tmp_path)
    for name, data in BASE_FILES.items():
        assert (out / BASE_VD / name).read_bytes() == data  # 束縛の記録は基準の実験の物で上書き
    for name, data in BASE_RUN_FILES.items():
        assert (out / "runs" / BASE_RUN / name).read_bytes() == data
    assert not (tmp_path / "work" / "baseline_stage").exists()
    assert not (out / BASE_VD / NOT_DELIVERED_FILE).exists()  # 渡せたときは理由のファイルを置かない
    # 基準の実験の物は 1 つも上げない（正本・staging・共有の写しのどれにも書かない）
    assert _baseline_writes(s) == []
    for key, stored in before.items():
        if BASE in key or BASE_RUN in key:
            assert s.store.objects[key] is stored
    if shared:
        assert s.store.keys(f"runs/{BASE_RUN}/") == []
    # カードの版のディレクトリと run の詳細の反映は今までどおり
    assert s.store.text(VD + "exit_code.txt") == "0\n"
    assert VD + "experiment_outcome.json" in s.store.objects
    assert f"runs/{RUN}/manifest.json" in s.store.objects
    assert s.store.keys(f"jobs/{JOB}/staging/") == []


def _assert_not_delivered(s: Setup, tmp_path: Path, reason: str) -> None:
    done = s.done()
    assert done["status"] == "ok" and done["failures"] == [] and done["conflicts"] == []
    assert done["exit_code"] == 0
    assert done["baseline"]["experiment"] == BASE
    assert done["baseline"]["state"] == agents.BASELINE_NOT_DELIVERED
    assert reason in done["baseline"]["detail"]
    assert tuple(done) == BASELINE_DONE_KEYS
    assert f"jobs/{JOB}/prepare_failed.json" not in s.store.objects
    out = _out(tmp_path)
    assert not (out / BASE_VD / "experiment_outcome.json").exists()
    assert not (out / "runs" / BASE_RUN).exists()
    assert not (tmp_path / "work" / "baseline_stage").exists()
    # 基準の実験の版のディレクトリに理由のファイルを置く（人間の決定 2026-12-20）
    reason_file = out / BASE_VD / NOT_DELIVERED_FILE
    data = reason_file.read_bytes()
    payload = json.loads(data.decode("utf-8"))
    assert payload == {
        "schema_version": 1,
        "experiment": BASE,
        "reason": done["baseline"]["detail"],
    }
    expected = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    assert data == expected.encode("utf-8")
    # 理由のファイルはどこにも上げない（正本の runs/・共有の写し・仕事の保存先 jobs/ のどれにも）
    assert _baseline_writes(s) == []
    assert not any(key.endswith(NOT_DELIVERED_FILE) for key in s.store.written())
    assert not any(key.endswith(NOT_DELIVERED_FILE) for key in s.store.objects)
    # カードは今までどおり実行されて反映された
    assert s.store.text(VD + "exit_code.txt") == "0\n"
    assert f"runs/{RUN}/manifest.json" in s.store.objects


def test_baseline_digest_mismatch_is_not_delivered_and_card_runs(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    _seed_baseline(s, "")
    s.put_job(s.spec(baseline=_baseline_spec(False, listing_digest="0" * 64)))
    assert s.agent().run() == agents.EXIT_DONE
    _assert_not_delivered(s, tmp_path, "ダイジェスト")


def test_baseline_shared_copy_with_other_digest_is_not_delivered(tmp_path: Path) -> None:
    """共有の写しの保存先の名前は一覧のダイジェストで決まる。中身が違えば渡さない。"""
    s = Setup(tmp_path)
    source = shared_baseline_prefix(BASE, _base_digest())
    _seed_baseline(s, source)
    s.store.seed(source + BASE_VD + "extra.json", b"{}")
    s.put_job(s.spec(baseline=_baseline_spec(True)))
    assert s.agent().run() == agents.EXIT_DONE
    _assert_not_delivered(s, tmp_path, "ダイジェスト")


def test_baseline_missing_version_dir_is_not_delivered(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.put_job(s.spec(baseline=_baseline_spec(False)))
    assert s.agent().run() == agents.EXIT_DONE
    _assert_not_delivered(s, tmp_path, "一覧が空")


@pytest.mark.parametrize(
    ("drop", "reason"),
    [
        ("manifest.json", "manifest.json が無い"),
        ("result.json", "result.json が読めない"),
        ("eval/" + "8" * 64 + "/evaluation.json", "評価の成果物"),
    ],
)
def test_baseline_incomplete_run_is_not_delivered(tmp_path: Path, drop: str, reason: str) -> None:
    """基準の run の詳細が欠ければ渡さない（手順 7 で書きかけの run としてカードを失敗に
    しない）。"""
    s = Setup(tmp_path)
    _seed_baseline(s, "")
    if drop.endswith("evaluation.json"):
        s.store.seed(f"runs/{BASE_RUN}/{drop}", b"{}")  # result_digest が無い
    else:
        s.store.objects.pop(f"runs/{BASE_RUN}/{drop}")
    s.put_job(s.spec(baseline=_baseline_spec(False)))
    assert s.agent().run() == agents.EXIT_DONE
    _assert_not_delivered(s, tmp_path, reason)


def test_baseline_unknown_run_is_not_delivered(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    _seed_baseline(s, "")
    s.put_job(s.spec(baseline=_baseline_spec(False, runs=(BASE_RUN, "a" * 64))))
    assert s.agent().run() == agents.EXIT_DONE
    _assert_not_delivered(s, tmp_path, "manifest.json が無い")


@pytest.mark.parametrize("op", ["list", "download"])
def test_baseline_store_error_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op: str
) -> None:
    s = Setup(tmp_path)
    _seed_baseline(s, "")
    s.put_job(s.spec(baseline=_baseline_spec(False)))
    original = getattr(s.store, op)

    def failing(key: str, *args: Any) -> Any:
        if BASE in key or BASE_RUN in key:
            raise StoreError(f"偽物の失敗（{op} {key}）")
        return original(key, *args)

    monkeypatch.setattr(s.store, op, failing)
    assert s.agent().run() == agents.EXIT_DONE
    _assert_not_delivered(s, tmp_path, "保存先から取ってこられない")


def test_baseline_prepare_window_overrun_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """基準の実験を取ってくる間に準備の枠を超えたら、準備の失敗にせず基準の実験なしで進める。"""
    s = Setup(tmp_path)
    _seed_baseline(s, "")
    s.put_job(s.spec(baseline=_baseline_spec(False)))
    original = s.store.download

    def slow(key: str, path: Path) -> str:
        if BASE in key:
            s.system.clock = agents.PREPARE_SECONDS + 1
        return original(key, path)

    monkeypatch.setattr(s.store, "download", slow)
    assert s.agent().run() == agents.EXIT_DONE
    _assert_not_delivered(s, tmp_path, "準備の枠")


def test_baseline_move_failure_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """移す途中で失敗したら、移した物を消して入力からも外す（中途半端な基準の実験を見せない）。"""
    s = Setup(tmp_path)
    _seed_baseline(s, "")
    s.put_job(s.spec(baseline=_baseline_spec(False)))
    original = os.replace
    calls: list[str] = []

    def flaky(src: Any, dst: Any) -> None:
        if "baseline_stage" in str(src):
            calls.append(str(dst))
            if len(calls) == 3:
                raise OSError("偽物の失敗（移す）")
        original(src, dst)

    monkeypatch.setattr(os, "replace", flaky)  # 計算機の係の `os.replace`
    assert s.agent().run() == agents.EXIT_DONE
    assert len(calls) == 3
    _assert_not_delivered(s, tmp_path, "移す")


def test_job_without_baseline_has_no_baseline_key(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    _seed_baseline(s, "")
    s.put_job(s.spec())
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert "baseline" not in done and tuple(done) == DONE_KEYS
    assert not (_out(tmp_path) / "runs" / BASE_RUN).exists()
    assert json.loads(s.store.text(f"jobs/{JOB}/job.json"))["schema_version"] == 1


def test_not_delivered_reason_file_is_not_uploaded_for_out_prefix_jobs(tmp_path: Path) -> None:
    """正本に触れない仕事（`jobs/<id>/out/` に置く仕事）でも、理由のファイルは上げない。"""
    s = Setup(tmp_path)
    prefix = out_prefix(JOB)
    s.store.objects.pop(VD + "launch.json")
    _seed_baseline(s, "")
    s.put_job(
        s.spec(
            output_prefix=prefix,
            version_dir=VersionDirSpec("exp_a", 1, listing_digest({})),
            baseline=_baseline_spec(False, listing_digest="0" * 64),
        )
    )
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert done["status"] == "ok" and done["baseline"]["state"] == agents.BASELINE_NOT_DELIVERED
    assert (_out(tmp_path) / BASE_VD / NOT_DELIVERED_FILE).is_file()
    assert _baseline_writes(s) == []
    assert not any(key.endswith(NOT_DELIVERED_FILE) for key in s.store.written())
    assert f"{prefix}{VD}exit_code.txt" in s.store.objects


def test_reason_file_write_failure_is_cleaned_and_card_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """理由のファイルを置けなくても準備の失敗にしない。書きかけは消し、上げない。"""
    s = Setup(tmp_path)
    _seed_baseline(s, "")
    s.put_job(s.spec(baseline=_baseline_spec(False, listing_digest="0" * 64)))
    original = Path.write_bytes

    def failing(self: Path, data: bytes) -> int:
        if self.name == NOT_DELIVERED_FILE:
            original(self, data[:3])
            raise OSError("偽物の失敗（理由のファイル）")
        return original(self, data)

    monkeypatch.setattr(Path, "write_bytes", failing)
    assert s.agent().run() == agents.EXIT_DONE
    done = s.done()
    assert done["status"] == "ok" and done["baseline"]["state"] == agents.BASELINE_NOT_DELIVERED
    assert not (_out(tmp_path) / BASE_VD / NOT_DELIVERED_FILE).exists()
    assert not any(key.endswith(NOT_DELIVERED_FILE) for key in s.store.written())


# --- 共有の写しの保存先 `runs/shared-baselines/` を正本と取り違えない（人間の決定 2026-12-20） ---


def test_binding_pattern_does_not_match_shared_copies() -> None:
    """探索の束縛の記録の形は `runs/experiments/` で始まる名前だけに当たる。"""
    shared = shared_baseline_prefix(BASE, _base_digest())
    assert shared.startswith(SHARED_BASELINES_PREFIX) and shared.startswith("runs/")
    for name in ("search/ledger_execution.json", "search.2/ledger_execution.json"):
        assert agents._BINDING.fullmatch(BASE_VD + name) is not None
        assert agents._BINDING.fullmatch(shared + BASE_VD + name) is None
        assert agents._BINDING.search(shared + BASE_VD + name) is not None  # 部分には当たる
        assert agents._BINDING.match(shared + BASE_VD + name) is None


def test_bindings_fetch_skips_shared_copies(tmp_path: Path) -> None:
    """探索の束縛の記録を取ってくるときに、共有の写しの下の物を取ってこない（基準の実験の無い
    仕事）。共有の写しの保存先にも何も書かない。"""
    s = Setup(tmp_path)
    shared = shared_baseline_prefix(BASE, _base_digest())
    _seed_baseline(s, shared)
    s.store.seed("runs/experiments/other/v2/search/ledger_execution.json", b'{"other": 1}')
    s.put_job(s.spec(experiment_bindings=True))
    assert s.agent().run() == agents.EXIT_DONE
    downloads = [key for op, key in s.store.calls if op == "download"]
    assert "runs/experiments/other/v2/search/ledger_execution.json" in downloads
    assert not any(key.startswith(SHARED_BASELINES_PREFIX) for key in downloads)
    assert not (_out(tmp_path) / "runs" / "shared-baselines").exists()
    assert not (_out(tmp_path) / BASE_VD).exists()
    assert not any(key.startswith(SHARED_BASELINES_PREFIX) for key in s.store.written())


def test_upload_never_writes_under_shared_copies(tmp_path: Path) -> None:
    """run の詳細の上げ込みは `runs/<16 進 64 文字>/` だけを見る。ほかの成果物の上げ込みは、
    共有の写しの保存先の下の物を上げず、`unsupported` にもせずに黙って飛ばす（コマンドがそこに
    書いても。リンクも。D45 第18節の仮置き A3a-18 = B）。"""
    out = tmp_path / "out"
    shared = shared_baseline_prefix(BASE, _base_digest())
    run_dir = out / shared / "runs" / BASE_RUN
    for name, data in BASE_RUN_FILES.items():
        (run_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (run_dir / name).write_bytes(data)
    (out / shared / BASE_VD).mkdir(parents=True)
    (out / shared / BASE_VD / "experiment_outcome.json").write_bytes(b"{}")
    (out / shared / BASE_VD / "link.json").symlink_to(out / shared / BASE_VD / "missing.json")
    store = FakeObjectStore()
    runs = upload_runs(store, out_root=out, output_prefix="", staging_prefix="s/", inputs={})
    assert runs.objects == 0 and runs.unsupported == [] and runs.incomplete == []
    for output_prefix in ("", out_prefix(JOB)):
        other = upload_other_outputs(
            store,
            out_root=out,
            output_prefix=output_prefix,
            inputs={},
            skip_prefixes=(VD,),
            exclude_names=frozenset(),
        )
        assert other.objects == 0 and other.unsupported == [] and other.conflicts == []
    assert store.written() == []


def test_command_writing_under_shared_copies_is_skipped_silently(tmp_path: Path) -> None:
    """コマンドが成果物の木の `runs/shared-baselines/` の下に書いても、計算機の係はどの頭にも
    上げず、上げきれない物にもしない（`done.json` は `ok`・失敗なし。D45 第18節の仮置き
    A3a-18 = B）。ほかの成果物はふだんどおり上げる。"""
    s = Setup(tmp_path)
    s.put_job(s.spec())
    assert s.agent(mode="write_shared").run() == agents.EXIT_DONE
    done = s.done()
    assert done["status"] == "ok" and done["failures"] == [] and done["conflicts"] == []
    assert done["incomplete_runs"] == []
    assert not any(SHARED_BASELINES_PREFIX in key for key in s.store.written())
    assert not any("shared-baselines" in key for key in s.store.objects)
    assert f"runs/{RUN}/manifest.json" in s.store.objects
    assert s.store.text(VD + "exit_code.txt") == "0\n"
