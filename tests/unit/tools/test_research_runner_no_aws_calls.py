"""リポジトリの計算の場所の設定（`configs/runner/compute.yaml`）で組み立てた Voyager Research
Engine が、AWS と S3 を 1 回も呼ばないこと（D71 第4節の順 5）。

D71 第2.2節の表が挙げる「全部のカードを Mac で実行しても残る呼び出し」を、1 つずつ 2 つの設定で
動かす。リポジトリの設定（試行台帳の宣言は手元）では 0 回。AWS を使う形の設定では、同じ状態・同じ
処理で、その行の呼び出し（サービス・操作・物の名前）が記録される。後の方は、偽物がその呼び出しを
見落とさないことの検査で、残っている行を全部、実際に動かす（コードを読んだだけの行は無い）。
表の「料金の取得」は、取得するコードを消したので（D71 第3.11.5節の (2)）、研究画面の 5 分ごとの
処理を丸ごと動かし、どちらの設定でも 1 回も呼ばないことを見る。

AWS は呼ばない: boto3 の session を、呼び出しを記録する偽物に替える。S3 の偽物は、手元のメモリの物で
答える（途中で失敗して、後ろの呼び出しに届かないことが無いように）。EC2 と Cost Explorer は、
記録して「届かない」を返す。口を作る所（`cli.cloud_ports` など）は差し替えない。
Voyager Research Engine の本物の 1 歩は実行しない。状態とカードは人工で、成績の数値は扱わない。
"""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import boto3.session
import pytest
import yaml
from botocore.exceptions import EndpointConnectionError

from odyssey_fx.app.composition import trial_ledger_place
from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH
from odyssey_fx.evaluation.adapters.fs_store import FileSystemExperimentStore
from odyssey_fx.evaluation.domain.search import TrialLedgerLine
from tests.fixtures.assembled_runner import assembled_from_main
from tests.fixtures.compute_setting import AWS_COMPUTE
from tests.fixtures.evaluation.trial_ledger import experiment_id, ledger_path, started
from tests.fixtures.research_runner import CARD_ID, EXPERIMENT, QUEUE, RAW, Rig, make_rig
from tests.fixtures.research_store import BUCKET, MemoryS3
from tools.ops.baselines.share import PendingShare, pending_path, save_pending
from tools.ops.research_runner import cli
from tools.ops.research_runner.compute import COMPUTE_PATH, MAC_ONLY, PlaceStore, load_compute
from tools.ops.research_runner.ports import WorkerRequest
from tools.ops.research_runner.runner import Runner, _Context
from tools.ops.research_runner.state import CardState, GlobalState, StateStore
from tools.ops.research_runner.workers import ClaudeWorkers
from tools.viewer import progress_page
from tools.viewer.progress_data import Paths as ViewerPaths

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

SHIPPED = (Path(__file__).resolve().parents[3] / COMPUTE_PATH).read_bytes()
LEDGER_PATH = TRIAL_LEDGER_STORE_PATH.as_posix()
LOCAL_LEDGER = b"schema_version: 1\nstore: local\ns3: null\n"
S3_LEDGER = (
    b"schema_version: 1\nstore: s3\ns3:\n  bucket: odyssey-ledger\n  profile: odyssey-runner\n"
)

AWS = "h-20270101-aws-done"
SWITCHED = "h-20270101-mac-switched"
MIRRORED = "h-20270101-mac-mirrored"
EXP = {AWS: "c_aws_done", SWITCHED: "c_mac_switched", MIRRORED: "c_mac_mirrored"}
BASELINE = "baseline_breakout_both_h1_usdjpy_p6_d1_00000000"
DIGEST = "a" * 64
AT = "2026-12-20T00:00:00Z"
HOME = "2027-01-02T00:00:00Z"

#: 呼び出しの記録（サービスの名前, 操作の名前, S3 の物の名前か名前の頭）。
Call = tuple[str, str, str]
BINDING = f"runs/experiments/{EXP[MIRRORED]}/v1/search/ledger_execution.json"
RESULT = f"runs/experiments/{EXP[MIRRORED]}/v1/search/summary.json"
ON_S3 = f"runs/experiments/{EXP[AWS]}/v1/search/summary.json"


@dataclass
class FakeAws:
    """boto3 の client の偽物と、呼び出しの記録。"""

    calls: list[Call] = field(default_factory=list)
    #: S3 のバケットの名前 → 中身。
    buckets: dict[str, MemoryS3] = field(default_factory=dict)
    #: 偽なら、S3 も「届かない」を返す。
    s3_answers: bool = True

    def bucket(self, name: str) -> MemoryS3:
        return self.buckets.setdefault(name, MemoryS3())

    def call(self, service: str, operation: str, kwargs: dict[str, Any]) -> Any:
        target = str(kwargs.get("Key") or kwargs.get("Prefix") or "")
        self.calls.append((service, operation, target))
        if service != "s3" or not self.s3_answers:
            raise EndpointConnectionError(endpoint_url="https://example.invalid")
        bucket = self.bucket(kwargs["Bucket"])
        # 条件つきの書き込みの `IfMatch`（試行台帳）は、書き手が 1 つなので見ない。
        sent = {key: value for key, value in kwargs.items() if key != "IfMatch"}
        return getattr(bucket, operation)(**{**sent, "Bucket": BUCKET})


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> FakeAws:
    fake = FakeAws()

    class Client:
        def __init__(self, service: str) -> None:
            self.service = service

        def __getattr__(self, name: str) -> Callable[..., Any]:
            return lambda **kwargs: fake.call(self.service, name, kwargs)

    class Session:
        def __init__(self, **kwargs: object) -> None:
            pass

        def client(self, service: str, **kwargs: object) -> Client:
            return Client(service)

    monkeypatch.setattr(boto3.session, "Session", Session)
    fake.bucket("odyssey-ledger").objects["trial_ledger.jsonl"] = (b"", {})
    fake.bucket("odyssey-research-bucket").objects[ON_S3] = (b"{}", {})
    return fake


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    """持ち帰り済みの 2 枚（AWS のカードと、正本を S3 に切り替えた Mac のカード）、写しの途中だった
    Mac のカード 1 枚、上げる順番を待つ比較の基準 1 本がある、切り替えの直後の状態。"""
    made = make_rig(tmp_path)
    places = PlaceStore(made.paths.cloud_dir)
    places.fix(AWS, "aws", AT)
    places.fix(SWITCHED, "mac", AT, mirror=True)
    places.switch_results(SWITCHED, AT)
    places.fix(MIRRORED, "mac", AT, mirror=True)
    for card_id in (AWS, SWITCHED):
        places.mark_brought_home(card_id, HOME, [f"runs/experiments/{EXP[card_id]}/v1"])
    store = StateStore(made.paths.state_dir)
    for card_id, experiment in EXP.items():
        store.save_card(
            CardState(
                card_id=card_id,
                mouth="human",
                phase="C14",
                taken_at=AT,
                symbol="USDJPY",
                experiment=experiment,
                version=1,
                repro="MATCH",
                review="NOT_ADVANCE",
                checks={"gate_passed": True},
            )
        )
        folder = made.paths.version_dir(experiment, 1)
        folder.mkdir(parents=True)
        (folder / "search").mkdir()
        (folder / "search" / "ledger_execution.json").write_text("{}")
        (folder / "search" / "summary.json").write_text("{}")
    store.save_global(GlobalState(boot_id="boot-1", cards=list(EXP), weekly_last_week="2026-11-16"))
    made.world.record_finished(*EXP)
    save_pending(
        pending_path(made.paths.state_dir / "baselines" / "share", BASELINE),
        PendingShare(experiment=BASELINE, digest=DIGEST, requested_at=AT),
    )

    def run_ids(version_dir: Path) -> tuple[str, ...]:
        """実験ごとに別の run（ほかのカードと共有しない）。"""
        return (hashlib.sha256(version_dir.parent.name.encode()).hexdigest(),)

    made.evaluation.run_ids = run_ids  # type: ignore[method-assign]
    return made


def _declare(rig: Rig, compute: bytes, ledger: bytes) -> None:
    """2 つの設定を、偽の `origin/main` と、ふだんのフォルダに置く。"""
    rig.world.put_on_main({COMPUTE_PATH: compute, LEDGER_PATH: ledger})
    for name, data in ((COMPUTE_PATH, compute), (LEDGER_PATH, ledger)):
        path = rig.world.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _aws_compute(rig: Rig) -> bytes:
    data = yaml.safe_load(AWS_COMPUTE)
    data["aws"]["workcopy_root"] = str(rig.world.repo.parent / "workcopy")
    return yaml.safe_dump(data).encode("utf-8")


def _context(rig: Rig) -> _Context:
    store = StateStore(rig.paths.state_dir)
    state = store.load_global()
    assert state is not None
    cards = {card_id: store.load_card(card_id) for card_id in state.cards}
    return _Context(state, cards, rig.clock.now(), rig.world.main)


# --- D71 第2.2節の表の呼び出しを 1 つずつ ---------------------------------------------------------

Part = Callable[[Rig, Runner, ClaudeWorkers], object]


def _append(rig: Rig, runner: Runner, workers: ClaudeWorkers) -> None:
    """試行台帳の追記の操作（宣言が指す保存先に、人工の 1 行を足す）。"""
    root = rig.world.repo
    ledger_path(root).parent.mkdir(parents=True, exist_ok=True)
    ledger_path(root).write_bytes(b"")
    store = FileSystemExperimentStore(
        root=root / "runs" / "experiments",
        experiment_name="c_new",
        experiment_version=1,
        identity_of=lambda manifest: experiment_id("a"),
        repo_root=root,
        trial_ledger=trial_ledger_place(root),
    )
    line = TrialLedgerLine.of(started("a"), None)
    assert store.append_trial_ledger(line) == line
    wrote_here = ledger_path(root).read_bytes() != b""
    assert wrote_here is (store.trial_ledger is None)


def _ideator_input(rig: Rig, runner: Runner, workers: ClaudeWorkers) -> object:
    return workers._bundle_runs(WorkerRequest(role="ideator", attempt=1), None)


def _upkeep(rig: Rig, runner: Runner, workers: ClaudeWorkers) -> None:
    runner._store_upkeep(_context(rig))


LEDGER = "trial_ledger.jsonl"
#: 表の呼び出し → 動かす処理と、AWS を使う形の設定で記録されるはずの呼び出し。1 つの処理が複数の
#: 呼び出しを持つ行は、物の名前で見分ける（手元だけにある物を書く・S3 だけにある物を読む）。
PARTS: dict[str, tuple[Part, Call]] = {
    "試行台帳の追記": (_append, ("s3", "put_object", LEDGER)),
    "試行台帳を実行用の worktree に写す": (
        lambda rig, runner, _: runner._ledger_mirror(_context(rig)),
        ("s3", "get_object", LEDGER),
    ),
    "束縛の記録の写し": (_upkeep, ("s3", "put_object", BINDING)),
    "作業用の写し": (_upkeep, ("s3", "get_object", ON_S3)),
    "Mac の結果の写し": (_upkeep, ("s3", "put_object", RESULT)),
    "残った計算機の確認": (
        lambda rig, runner, _: runner._cloud_strays(_context(rig)),
        ("ec2", "describe_instances", ""),
    ),
    "片づけ": (
        lambda rig, runner, _: runner._tidy(_context(rig)),
        ("s3", "list_objects_v2", f"runs/reproductions/{EXP[AWS]}/v1/"),
    ),
    "比較の基準の共有": (
        lambda rig, runner, _: runner._baseline_share(_context(rig)),
        ("s3", "get_object", f"runs/shared-baselines/{BASELINE}/{DIGEST}/complete.json"),
    ),
    "発想役の入力": (_ideator_input, ("s3", "get_object", ON_S3)),
}


@pytest.mark.parametrize("name", PARTS)
def test_each_remaining_call_stops_with_the_shipped_setting(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, aws: FakeAws, name: str
) -> None:
    part, _ = PARTS[name]
    _declare(rig, SHIPPED, LOCAL_LEDGER)
    runner, workers = assembled_from_main(rig, monkeypatch)
    part(rig, runner, workers)
    assert aws.calls == []


@pytest.mark.parametrize("name", PARTS)
def test_the_same_call_is_seen_with_the_aws_setting(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, aws: FakeAws, name: str
) -> None:
    """上のテストが、その行の呼び出しを見落とさないこと。"""
    part, expected = PARTS[name]
    _declare(rig, _aws_compute(rig), S3_LEDGER)
    runner, workers = assembled_from_main(rig, monkeypatch)
    part(rig, runner, workers)
    assert expected in aws.calls


@pytest.mark.parametrize("aws_setting", [False, True])
def test_the_progress_page_never_reaches_aws(rig: Rig, aws: FakeAws, aws_setting: bool) -> None:
    """研究画面の 5 分ごとの処理（前は 1 日 1 回、料金を取得していた）は、AWS を使う形の設定が
    残っていても、1 回も呼ばない（取得するコードが無い）。"""
    if aws_setting:
        _declare(rig, _aws_compute(rig), S3_LEDGER)
    else:
        _declare(rig, SHIPPED, LOCAL_LEDGER)

    def git(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(command), 0, "a" * 40 + "\n", "")

    def rebuild(command: Sequence[str], cwd: Path) -> tuple[int, str]:
        if "--out" in command:
            Path(command[command.index("--out") + 1]).write_text("page", encoding="utf-8")
        return 0, ""

    repo = rig.world.repo
    now = rig.clock.now()
    assert progress_page.tick(repo, now=now, git=progress_page.Git(git), rebuild=rebuild) == 0
    assert ViewerPaths(repo).page.is_file() and ViewerPaths(repo).fingerprint_local.is_file()
    assert aws.calls == []


def test_the_two_listings_of_the_version_records_are_seen_with_the_aws_setting(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, aws: FakeAws
) -> None:
    """表の 3 行目の、版のディレクトリの記録の全部の一覧 2 回も見落とさないこと。1 回目は束縛の
    記録の写し（`mirror_bindings`。束縛の記録を書く前）、2 回目は作業用の写し（`sync_tree`。Mac の
    結果を書いた後、S3 だけにある物を読む前）。"""
    _declare(rig, _aws_compute(rig), S3_LEDGER)
    runner, workers = assembled_from_main(rig, monkeypatch)
    _upkeep(rig, runner, workers)
    listings = [
        index
        for index, (service, name, target) in enumerate(aws.calls)
        if (service, name, target.rstrip("/")) == ("s3", "list_objects_v2", "runs/experiments")
    ]
    assert len(listings) == 2, aws.calls
    first, second = listings
    assert first < aws.calls.index(("s3", "put_object", BINDING))
    assert aws.calls.index(("s3", "put_object", RESULT)) < second
    assert second < aws.calls.index(("s3", "get_object", ON_S3))


# --- 組み立てた Voyager Research Engine の 1 歩を、続けて -----------------------------------------


def _steps(rig: Rig, monkeypatch: pytest.MonkeyPatch, count: int) -> list[str]:
    notes: list[str] = []
    for _ in range(count):
        rig.clock.advance(minutes=5)
        runner, _workers = assembled_from_main(rig, monkeypatch)
        notes.extend(runner.step().notes)
    return notes


def test_steps_with_a_new_card_never_reach_aws(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, aws: FakeAws
) -> None:
    """新しいカードを取り出して Mac で探索し、終わったカードを片づける間、1 回も呼ばない。"""
    _declare(rig, SHIPPED, LOCAL_LEDGER)
    rig.world.put_on_main({QUEUE: RAW})
    runner, workers = assembled_from_main(rig, monkeypatch)
    assert (runner.ports.stores, runner.ports.cloud, runner.ports.ledger) == (None, None, None)
    assert workers.stores is None
    notes = _steps(rig, monkeypatch, 2)
    assert rig.card(CARD_ID)["phase"] == "C4"
    assert rig.wrapper.launched[0]["dir"] == rig.paths.version_dir(EXPERIMENT, 1)
    rig.wrapper.finish(0, 0, lines=2)
    notes += _steps(rig, monkeypatch, 10)
    assert rig.card(CARD_ID)["phase"] != "C4"
    places = PlaceStore(rig.paths.cloud_dir)
    assert places.place_of(CARD_ID) == "mac" and not places.mirror_target(CARD_ID)
    for card_id in EXP:
        assert set(rig.card(card_id)["checks"]["deleted_places"]) == {"run:v1", "repro:v1"}
    assert not places.results_on_s3(MIRRORED)
    assert not (rig.paths.cloud_dir / "jobs").exists()
    assert not (rig.paths.cloud_dir / "ledger_mirror.json").exists()
    assert not [note for note in notes if "保存先に届かない" in note or "AWS" in note], notes
    assert aws.calls == []


def test_the_shipped_compute_setting_alone_leaves_only_the_ledger_calls(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, aws: FakeAws
) -> None:
    """試行台帳の宣言が S3 のままなら、止まらないのは試行台帳の呼び出しだけ（計算の場所の設定は、
    台帳の保存先を変えない）。2 つの PR を、試行台帳の宣言、計算の場所の順に入れる。"""
    aws.s3_answers = False
    _declare(rig, SHIPPED, S3_LEDGER)
    runner, _workers = assembled_from_main(rig, monkeypatch)
    assert runner.ports.stores is None and runner.ports.cloud is None
    assert runner.ports.ledger is not None
    notes = _steps(rig, monkeypatch, 3)
    assert any("試行台帳の保存先に届かない" in note for note in notes)
    assert aws.calls and {target for _, _, target in aws.calls} == {LEDGER}
    assert {(service, name) for service, name, _ in aws.calls} <= {
        ("s3", "head_object"),
        ("s3", "get_object"),
    }


def test_the_status_command_reads_the_shipped_setting_without_aws(
    rig: Rig, aws: FakeAws, capsys: pytest.CaptureFixture[str]
) -> None:
    _declare(rig, SHIPPED, LOCAL_LEDGER)
    assert load_compute(rig.world.repo / COMPUTE_PATH) == MAC_ONLY
    assert cli.main(["status", "--repo", str(rig.world.repo)]) == 0
    assert AWS in capsys.readouterr().out
    assert aws.calls == []
