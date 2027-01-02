"""組み立てた Voyager Research Engine・`status`・研究画面が、AWS と S3 を 1 回も呼ばないこと
（D71 第4節の順 5、仮決定 177・214）。

AWS を使うコードは `tools/ops/` と `tools/viewer/` から消した（import のガードテストは
`tests/architecture/test_viewer_does_not_import_aws.py`）。boto3 は、S3 の試行台帳のために `src/` に
残っている（消すのは D71 第3.11.5節の (3)）。ここでは boto3 の session を、作られたことと操作の
名前を記録する偽物に替え、リポジトリの設定で、過去に AWS で実行したカードがあっても、どの処理も
0 回であることを見る。偽物が呼び出しを見落とさないことは、試行台帳の宣言を S3 にした追記で確かめる。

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
from botocore.exceptions import EndpointConnectionError

from odyssey_fx.app.composition import trial_ledger_place
from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH
from odyssey_fx.evaluation.adapters.fs_store import FileSystemExperimentStore
from odyssey_fx.evaluation.domain.search import TrialLedgerLine
from tests.fixtures.assembled_runner import assembled_from_main
from tests.fixtures.evaluation.trial_ledger import experiment_id, ledger_path, started
from tests.fixtures.place_records import switch_to_s3
from tests.fixtures.research_runner import CARD_ID, EXPERIMENT, QUEUE, RAW, Rig, make_rig
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli
from tools.ops.research_runner.compute import COMPUTE_PATH, PlaceStore
from tools.ops.research_runner.state import CardState, GlobalState, StateStore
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
EXP = {AWS: "c_aws_done", SWITCHED: "c_mac_switched"}
AT = "2026-12-20T00:00:00Z"
HOME = "2027-01-02T00:00:00Z"


@dataclass
class FakeAws:
    """boto3 の session の偽物と、呼び出しの記録（サービスの名前, 操作の名前）。"""

    sessions: int = 0
    calls: list[tuple[str, str]] = field(default_factory=list)


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> FakeAws:
    fake = FakeAws()

    class Client:
        def __init__(self, service: str) -> None:
            self.service = service

        def __getattr__(self, name: str) -> Callable[..., Any]:
            def call(**kwargs: object) -> Any:
                fake.calls.append((self.service, name))
                raise EndpointConnectionError(endpoint_url="https://example.invalid")

            return call

    class Session:
        def __init__(self, **kwargs: object) -> None:
            fake.sessions += 1

        def client(self, service: str, **kwargs: object) -> Client:
            return Client(service)

    monkeypatch.setattr(boto3.session, "Session", Session)
    return fake


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    """持ち帰り済みの 2 枚（AWS のカードと、正本を S3 に切り替えた Mac のカード）がある状態。"""
    made = make_rig(tmp_path)
    places = PlaceStore(made.paths.cloud_dir)
    places.fix(AWS, "aws", AT)
    switch_to_s3(places, SWITCHED)
    store = StateStore(made.paths.state_dir)
    for card_id, experiment in EXP.items():
        places.mark_brought_home(card_id, HOME, [f"runs/experiments/{experiment}/v1"])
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
        folder = made.paths.version_dir(experiment, 1) / "search"
        folder.mkdir(parents=True)
        (folder / "ledger_execution.json").write_text("{}")
    store.save_global(GlobalState(boot_id="boot-1", cards=list(EXP), weekly_last_week="2026-11-16"))
    made.world.record_finished(*EXP)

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


def _append(rig: Rig) -> None:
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


def test_appending_to_the_ledger_stays_local_with_the_shipped_setting(
    rig: Rig, aws: FakeAws
) -> None:
    _declare(rig, SHIPPED, LOCAL_LEDGER)
    _append(rig)
    assert ledger_path(rig.world.repo).read_bytes() != b""
    assert (aws.sessions, aws.calls) == (0, [])


def test_the_fake_sees_a_call(rig: Rig, aws: FakeAws) -> None:
    """上と下のテストの偽物が、boto3 の呼び出しを見落とさないこと。"""
    _declare(rig, SHIPPED, S3_LEDGER)
    with pytest.raises(Exception, match="."):
        _append(rig)
    assert aws.sessions > 0 and {service for service, _ in aws.calls} == {"s3"}


def test_the_progress_page_never_reaches_aws(rig: Rig, aws: FakeAws) -> None:
    """研究画面の 5 分ごとの処理（前は 1 日 1 回、料金を取得していた）。"""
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
    assert (aws.sessions, aws.calls) == (0, [])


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
    notes = _steps(rig, monkeypatch, 2)
    assert rig.card(CARD_ID)["phase"] == "C4"
    assert rig.wrapper.launched[0]["dir"] == rig.paths.version_dir(EXPERIMENT, 1)
    rig.wrapper.finish(0, 0, lines=2)
    notes += _steps(rig, monkeypatch, 10)
    assert rig.card(CARD_ID)["phase"] != "C4"
    places = PlaceStore(rig.paths.cloud_dir)
    assert places.place_of(CARD_ID) == "mac"
    for card_id in EXP:
        assert set(rig.card(card_id)["checks"]["deleted_places"]) == {"run:v1", "repro:v1"}
    assert sorted(path.name for path in rig.paths.cloud_dir.iterdir()) == ["places"]
    assert not [note for note in notes if "保存先" in note or "AWS" in note], notes
    assert (aws.sessions, aws.calls) == (0, [])


def test_a_ledger_declared_on_s3_stops_before_the_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, aws: FakeAws
) -> None:
    """試行台帳の宣言が S3 なら、組み立ての時点でツールの失敗にし、1 歩を始めない（D71 §7.13）。"""
    _declare(rig, SHIPPED, S3_LEDGER)
    with pytest.raises(ToolFailure, match="手元でない"):
        assembled_from_main(rig, monkeypatch)
    assert (aws.sessions, aws.calls) == (0, [])


def test_an_old_aws_setting_takes_no_card_and_never_reaches_aws(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, aws: FakeAws
) -> None:
    """計算の場所の設定を AWS を使う形に戻しても、`mac` に倒さず、カードを取り出さない。"""
    _declare(rig, b"schema_version: 1\nplace: aws\naws:\n  research_bucket: b\n", LOCAL_LEDGER)
    rig.world.put_on_main({QUEUE: RAW})
    notes = _steps(rig, monkeypatch, 2)
    assert any("place: mac だけ" in note for note in notes)
    assert CARD_ID not in rig.state()["cards"]
    assert (aws.sessions, aws.calls) == (0, [])


def test_the_status_command_reads_the_shipped_setting_without_aws(
    rig: Rig, aws: FakeAws, capsys: pytest.CaptureFixture[str]
) -> None:
    _declare(rig, SHIPPED, LOCAL_LEDGER)
    assert cli.main(["status", "--repo", str(rig.world.repo)]) == 0
    assert AWS in capsys.readouterr().out
    assert (aws.sessions, aws.calls) == (0, [])
