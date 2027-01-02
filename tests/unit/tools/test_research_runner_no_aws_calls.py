"""リポジトリの計算の場所の設定（`configs/runner/compute.yaml`）で組み立てた Voyager Research
Engine が、AWS と S3 を 1 回も呼ばないこと（D71 第4節の順 5）。

D71 第2.2節の表が挙げる「全部のカードを Mac で実行しても残る呼び出し」を、1 つずつ 2 つの設定で
動かす。リポジトリの設定（試行台帳の宣言は手元）では 0 回。AWS を使う形の設定では、同じ状態・同じ
処理で呼び出しが起きる（この確かめ方で、呼び出しを見つけられることの確かめ）。

AWS は呼ばない: boto3 の session を、操作の名前を記録して「届かない」を返す偽物に替える。口を作る所
（`cli.cloud_ports` など）は差し替えない。Voyager Research Engine の本物の 1 歩は実行しない。状態と
カードは人工で、成績の数値は扱わない。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import boto3.session
import pytest
import yaml
from botocore.exceptions import EndpointConnectionError

from odyssey_fx.app.composition import trial_ledger_place
from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH
from tests.fixtures.assembled_runner import assembled_from_main
from tests.fixtures.compute_setting import AWS_COMPUTE
from tests.fixtures.research_runner import CARD_ID, EXPERIMENT, QUEUE, RAW, Rig, make_rig
from tools.ops.baselines.share import PendingShare, pending_path, save_pending
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner import cli
from tools.ops.research_runner.compute import COMPUTE_PATH, MAC_ONLY, PlaceStore, load_compute
from tools.ops.research_runner.ports import WorkerRequest
from tools.ops.research_runner.runner import Runner, _Context
from tools.ops.research_runner.state import CardState, GlobalState, StateStore
from tools.ops.research_runner.workers import ClaudeWorkers
from tools.viewer import aws_bill, progress_page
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
AT = "2026-12-20T00:00:00Z"
HOME = "2027-01-02T00:00:00Z"

Call = tuple[str, str]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[Call]:
    """boto3 の client への呼び出し（サービスの名前, 操作の名前）の記録。どれも「届かない」。"""
    found: list[Call] = []

    class Client:
        def __init__(self, service: str) -> None:
            self.service = service

        def __getattr__(self, name: str) -> Callable[..., Any]:
            def call(*args: object, **kwargs: object) -> Any:
                found.append((self.service, name))
                raise EndpointConnectionError(endpoint_url="https://example.invalid")

            return call

    class Session:
        def __init__(self, **kwargs: object) -> None:
            pass

        def client(self, service: str, **kwargs: object) -> Client:
            return Client(service)

    monkeypatch.setattr(boto3.session, "Session", Session)
    return found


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
        (folder / "search_binding.json").write_text("{}")
    store.save_global(GlobalState(boot_id="boot-1", cards=list(EXP), weekly_last_week="2026-11-16"))
    made.world.record_finished(*EXP)
    save_pending(
        pending_path(made.paths.state_dir / "baselines" / "share", BASELINE),
        PendingShare(experiment=BASELINE, digest="a" * 64, requested_at=AT),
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


def _append_place(rig: Rig, runner: Runner, workers: ClaudeWorkers) -> object:
    """試行台帳の追記の操作が向く保存先（手元のファイルなら `None`）。"""
    place = trial_ledger_place(rig.world.repo)
    return None if place is None else place.read()


def _bill(rig: Rig, runner: Runner, workers: ClaudeWorkers) -> None:
    progress_page._tick_bill(
        ViewerPaths(rig.world.repo),
        rig.clock.now(),
        aws_bill.CostExplorer.for_profile,
        lambda line: None,
    )


def _ideator_input(rig: Rig, runner: Runner, workers: ClaudeWorkers) -> object:
    return workers._bundle_runs(WorkerRequest(role="ideator", attempt=1), None)


PARTS: dict[str, tuple[Part, str]] = {
    "試行台帳の追記": (_append_place, "s3"),
    "試行台帳の写し": (lambda rig, runner, _: runner._ledger_mirror(_context(rig)), "s3"),
    "束縛の記録・Mac の結果の写しと、作業用の写し": (
        lambda rig, runner, _: runner._store_upkeep(_context(rig)),
        "s3",
    ),
    "残った計算機の確認": (lambda rig, runner, _: runner._cloud_strays(_context(rig)), "ec2"),
    "料金の取得": (_bill, "ce"),
    "片づけ": (lambda rig, runner, _: runner._tidy(_context(rig)), "s3"),
    "比較の基準の共有": (lambda rig, runner, _: runner._baseline_share(_context(rig)), "s3"),
    "発想役の入力": (_ideator_input, "s3"),
}


@pytest.mark.parametrize("name", PARTS)
def test_each_remaining_call_stops_with_the_shipped_setting(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, calls: list[Call], name: str
) -> None:
    part, _ = PARTS[name]
    _declare(rig, SHIPPED, LOCAL_LEDGER)
    runner, workers = assembled_from_main(rig, monkeypatch)
    part(rig, runner, workers)
    assert calls == []


@pytest.mark.parametrize("name", PARTS)
def test_the_same_call_is_seen_with_the_aws_setting(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, calls: list[Call], name: str
) -> None:
    """上のテストが、呼び出しを見つけられること（AWS を使う形の設定では、呼び出しが起きる）。"""
    part, service = PARTS[name]
    _declare(rig, _aws_compute(rig), S3_LEDGER)
    runner, workers = assembled_from_main(rig, monkeypatch)
    try:
        part(rig, runner, workers)
    except ToolFailure:
        pass  # 「届かない」を呼び手に返す処理もある
    assert {found for found, _ in calls} == {service}


# --- 組み立てた Voyager Research Engine の 1 歩を、続けて -----------------------------------------


def _steps(rig: Rig, monkeypatch: pytest.MonkeyPatch, count: int) -> list[str]:
    notes: list[str] = []
    for _ in range(count):
        rig.clock.advance(minutes=5)
        runner, _workers = assembled_from_main(rig, monkeypatch)
        notes.extend(runner.step().notes)
    return notes


def test_steps_with_a_new_card_never_reach_aws(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, calls: list[Call]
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
    assert calls == []


def test_the_shipped_compute_setting_alone_leaves_only_the_ledger_calls(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, calls: list[Call]
) -> None:
    """試行台帳の宣言が S3 のままなら、止まらないのは試行台帳の呼び出しだけ（計算の場所の設定は、
    台帳の保存先を変えない）。2 つの PR を、試行台帳の宣言、計算の場所の順に入れる。"""
    _declare(rig, SHIPPED, S3_LEDGER)
    runner, _workers = assembled_from_main(rig, monkeypatch)
    assert runner.ports.stores is None and runner.ports.cloud is None
    assert runner.ports.ledger is not None
    notes = _steps(rig, monkeypatch, 3)
    assert any("試行台帳の保存先に届かない" in note for note in notes)
    assert {service for service, _ in calls} == {"s3"}
    assert {name for _, name in calls} <= {"head_object", "get_object"}


def test_the_status_command_reads_the_shipped_setting_without_aws(
    rig: Rig, calls: list[Call], capsys: pytest.CaptureFixture[str]
) -> None:
    _declare(rig, SHIPPED, LOCAL_LEDGER)
    assert load_compute(rig.world.repo / COMPUTE_PATH) == MAC_ONLY
    assert cli.main(["status", "--repo", str(rig.world.repo)]) == 0
    assert AWS in capsys.readouterr().out
    assert calls == []
