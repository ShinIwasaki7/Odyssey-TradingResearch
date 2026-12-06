"""AWS のカードの最終検証の作業用の写し（D37 §5.3.4・§12 の順 8、決定 14・15、ADR-0050 第2項の 3。
実装 PR 8）。

AWS を呼ばない。偽物の S3（`MemoryS3`）と偽物の STS と、人工のバイト列のファイルだけを使う（封印の
データ・2024 年以降の値は使わない・開かない）。確かめること:

- 封印のデータは、最終検証の読み手の口（別の偽物の S3。研究の置き場の口とは別の名乗り）から、最終
  検証のコマンドが読む手元の場所にファイルのまま置かれ、版管理のファイル・元からある手元のファイルは
  取ってこない・上書きしない・消さない。
- 最終検証が終わったら、封印の写しを消し（手元だけ。届かなくても消す）、`final/` だけを正本に
  反映し、作業用の写しを消す。消すのは控えに書いた物だけ。
- 途中で失敗したら、取ってきた物をすべて消す。実行器が途中で止まった写しは、次の 1 歩が消す。
- 実行器の流れ（`place: aws` のカードの C12）: Mac の枠で最終検証を起動し、終わったら後始末してから
  いまの記録の PR へ進む。Mac のカードの最終検証は変わらない。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.research_runner import CARD_ID, EXPERIMENT, FINAL, make_rig
from tests.fixtures.research_store import (
    BUCKET,
    MemoryS3,
    client_error,
    memory_store,
)
from tests.fixtures.runner_ci import final_ledger
from tests.unit.tools.test_research_runner_cloud_flow import AwsWorld, _aws_card
from tools.ops.hypothesis_cards.repo import ToolFailure
from tools.ops.research_runner.final_copy import (
    FINAL_READER_ROLE,
    READ_OPERATIONS,
    READER_SESSION_SECONDS,
    STS_OPERATIONS,
    SWAP_TABLES_DIRECTORY,
    CopyRecord,
    NotEnoughSpace,
    S3Downloader,
    StoreDownloader,
    assume_final_reader,
    close_copy,
    discard_copy,
    open_copy,
    remove_sealed,
    sealed_places,
    session_name,
)
from tools.ops.research_runner.reflect import VersionDirConflict
from tools.ops.research_runner.runner import CloudPorts
from tools.ops.research_runner.store import StoreUnavailable, VersionDir, version_prefix

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "tools" / "cloud" / "aws" / "odyssey_foundation.yaml"
SNAPSHOT = "5" * 64
SWAP = "6" * 64
RUN = "7" * 64
PREFIX = version_prefix(EXPERIMENT, 2)
#: 人工のバイト列（価格ではない）。
ART = b"artificial bytes for the copy tests\n"
SEALED_PART = f"sealed/data/snapshots/{SNAPSHOT}/series-a/LEGACY_HOLDOUT/part-0.parquet"
SEALED_FILES = {
    SEALED_PART: ART,
    f"sealed/data/snapshots/{SNAPSHOT}/series-a/FORWARD_HOLDOUT/part-0.parquet": ART * 2,
    f"sealed/data/snapshots/{SNAPSHOT}/manifest.json": b"{}",  # 版管理: 取ってこない
    f"sealed/data/snapshots/_pending/{SNAPSHOT}/x/part.parquet": ART,  # 暫定: 取ってこない
    f"sealed/data/swap_tables/{SWAP}/table.csv": ART * 3,
    f"sealed/data/swap_tables/{SWAP}/manifest.json": b"{}",  # 版管理: 取ってこない
    "sealed/data/raw/oanda_mt5_sealed/file.csv": ART,  # 原データ: 最終検証は読まない
}
VERSION_FILES = {
    f"{PREFIX}/experiment_manifest.json": b'{"artificial": true}\n',
    f"{PREFIX}/experiment_outcome.json": b'{"artificial": 1}\n',
    f"{PREFIX}/search/ledger_execution.json": b'{"execution": 1}\n',
}
RUN_FILES = {
    f"runs/{RUN}/manifest.json": b'{"run": "artificial"}\n',
    f"runs/{RUN}/trace/part-0.parquet": ART * 4,
}


def _sealed_client() -> MemoryS3:
    client = MemoryS3(page_size=2)
    store = memory_store(client)
    for key, data in SEALED_FILES.items():
        store.write(key, data)
    client.calls.clear()
    return client


def _research_client() -> MemoryS3:
    client = MemoryS3(page_size=2)
    store = memory_store(client)
    for key, data in {**VERSION_FILES, **RUN_FILES}.items():
        store.write(key, data)
    client.calls.clear()
    return client


class _Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "repo"
        self.snapshots = self.repo / "data" / "snapshots"
        # 元からある手元のもの: 版管理の manifest と、研究期間の区分（写しの前からある）。
        (self.snapshots / SNAPSHOT / "series-a" / "RESEARCH_HISTORY").mkdir(parents=True)
        (self.snapshots / SNAPSHOT / "manifest.json").write_bytes(b'{"local": true}')
        (
            self.snapshots / SNAPSHOT / "series-a" / "RESEARCH_HISTORY" / "part-0.parquet"
        ).write_bytes(b"local research part")
        self.research = _research_client()
        self.sealed = _sealed_client()
        self.sessions: list[str] = []
        self.record = tmp_path / "state" / "final_copy" / f"{CARD_ID}.json"
        self.plan = tmp_path / "state" / "reflect" / f"{CARD_ID}--final.json"
        self.work_parent = tmp_path / "workcopy" / "private"
        self.work_root = self.work_parent / f"{CARD_ID}--final"

    def reader(self) -> StoreDownloader:
        self.sessions.append("named")
        return StoreDownloader(memory_store(self.sealed))

    def open(self, *, space: Callable[[int], bool] = lambda total: True) -> Path:
        return open_copy(
            self.record,
            card_id=CARD_ID,
            version_dir=VersionDir(memory_store(self.research), PREFIX),
            work_root=self.work_root,
            run_ids_of=lambda path: (RUN,),
            runs=StoreDownloader(memory_store(self.research)),
            sealed=self.reader,
            places=sealed_places(self.snapshots, self.repo),
            space_ok=space,
        )

    def close(self) -> Any:
        return close_copy(
            self.record,
            store=memory_store(self.research),
            plan_path=self.plan,
            work_parent=self.work_parent,
        )

    def sealed_paths(self) -> list[Path]:
        return [
            self.snapshots / SNAPSHOT / "series-a" / "LEGACY_HOLDOUT" / "part-0.parquet",
            self.snapshots / SNAPSHOT / "series-a" / "FORWARD_HOLDOUT" / "part-0.parquet",
            self.repo / SWAP_TABLES_DIRECTORY / SWAP / "table.csv",
        ]


# --- 名前と型板 -------------------------------------------------------------------------------


def test_the_reader_role_name_matches_the_template() -> None:
    template = TEMPLATE.read_text(encoding="utf-8")
    assert f"RoleName: {FINAL_READER_ROLE}\n" in template
    from odyssey_fx.app.final_run import SWAP_TABLES_DIRECTORY as used_by_final

    assert used_by_final == SWAP_TABLES_DIRECTORY


def test_the_operation_lists_are_read_only() -> None:
    assert STS_OPERATIONS == {"get_caller_identity", "assume_role"}
    assert READ_OPERATIONS == {"get_object", "list_objects_v2"}


def test_session_names_are_safe_and_short() -> None:
    assert session_name("h-20261120-dual-ema") == "odyssey-final-h-20261120-dual-ema"
    long = session_name("x/" * 60)
    assert len(long) == 64 and "/" not in long


class _Sts:
    def __init__(self, *, account: str = "0" * 12, credentials: dict[str, str] | None = None):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.account = account
        self.credentials = (
            {"AccessKeyId": "A", "SecretAccessKey": "B", "SessionToken": "C", "Expiration": "x"}
            if credentials is None
            else credentials
        )

    def get_caller_identity(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("get_caller_identity", kwargs))
        return {"Account": self.account}

    def assume_role(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("assume_role", kwargs))
        return {"Credentials": self.credentials}

    def get_session_token(self, **kwargs: Any) -> dict[str, Any]:  # pragma: no cover - 呼ばない
        raise AssertionError("許していない操作")


def test_the_reader_is_assumed_for_one_hour_with_the_runner_identity() -> None:
    sts = _Sts()
    credentials = assume_final_reader(sts, "odyssey-final-card")
    assert credentials == {"AccessKeyId": "A", "SecretAccessKey": "B", "SessionToken": "C"}
    assert [name for name, _ in sts.calls] == ["get_caller_identity", "assume_role"]
    request = sts.calls[1][1]
    assert request == {
        "RoleArn": f"arn:aws:iam::{'0' * 12}:role/{FINAL_READER_ROLE}",
        "RoleSessionName": "odyssey-final-card",
        "DurationSeconds": READER_SESSION_SECONDS,
    }
    assert READER_SESSION_SECONDS == 3600


def test_an_odd_identity_or_missing_credentials_is_a_tool_failure() -> None:
    with pytest.raises(ToolFailure):
        assume_final_reader(_Sts(account="not-an-account"), "n")
    with pytest.raises(ToolFailure):
        assume_final_reader(_Sts(credentials={"AccessKeyId": "A"}), "n")


# --- S3 から取ってくる口 ------------------------------------------------------------------------


def test_the_s3_downloader_lists_pages_and_streams_with_read_operations_only(
    tmp_path: Path,
) -> None:
    client = _sealed_client()
    source = S3Downloader(bucket=BUCKET, client_factory=lambda: client)
    found = source.list("sealed/data/snapshots")
    assert [info.key for info in found] == sorted(
        key for key in SEALED_FILES if key.startswith("sealed/data/snapshots/")
    )
    target = tmp_path / "out" / "part.parquet"
    assert source.download(SEALED_PART, target) == len(ART)
    assert target.read_bytes() == ART
    assert not list(target.parent.glob(".*"))  # 書きかけを残さない
    assert client.operations() <= READ_OPERATIONS


def test_the_s3_downloader_separates_denial_absence_and_unreachability(tmp_path: Path) -> None:
    client = _sealed_client()
    source = S3Downloader(bucket=BUCKET, client_factory=lambda: client)
    client.fail("list_objects_v2", client_error("AccessDenied", 403, "ListObjectsV2"))
    with pytest.raises(ToolFailure) as denied:
        source.list("sealed/data/snapshots")
    assert not isinstance(denied.value, StoreUnavailable)
    with pytest.raises(ToolFailure) as missing:
        source.download("sealed/data/none", tmp_path / "none")
    assert not isinstance(missing.value, StoreUnavailable)
    client.fail("get_object")
    with pytest.raises(StoreUnavailable):
        source.download(SEALED_PART, tmp_path / "part")


# --- 取ってくる・消す・反映する -----------------------------------------------------------------


def test_open_places_the_copies_where_the_final_command_reads(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    experiment_dir = setup.open()
    assert experiment_dir == setup.work_root / PREFIX
    for key, data in VERSION_FILES.items():
        assert (setup.work_root / key).read_bytes() == data
    for key, data in RUN_FILES.items():
        assert (setup.work_root / key).read_bytes() == data
    for path in setup.sealed_paths():
        assert path.is_file()
    # 版管理・暫定・原データは取ってこない。元からある手元のファイルは上書きしない。
    assert (setup.snapshots / SNAPSHOT / "manifest.json").read_bytes() == b'{"local": true}'
    assert not (setup.snapshots / "_pending").exists()
    assert not (setup.repo / SWAP_TABLES_DIRECTORY / SWAP / "manifest.json").exists()
    assert not (setup.repo / "data" / "raw").exists()
    # 研究の置き場の口は封印の接頭辞を読まない。読み手の口は封印の接頭辞だけを読む。
    assert not any(
        str(kwargs.get("Key", kwargs.get("Prefix", ""))).startswith("sealed/")
        for _, kwargs in setup.research.calls
    )
    assert all(
        str(kwargs.get("Key", kwargs.get("Prefix", ""))).startswith("sealed/data/")
        for _, kwargs in setup.sealed.calls
    )
    assert setup.sealed.operations() <= READ_OPERATIONS
    record = CopyRecord.load(setup.record)
    assert record is not None and record.ready
    assert sorted(record.sealed) == sorted(str(path) for path in setup.sealed_paths())
    assert setup.sessions == ["named", "named"]  # 一覧の後、取り寄せの前に名乗り直す


def test_close_removes_only_what_was_fetched_and_reflects_only_final(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    experiment_dir = setup.open()
    # 最終検証のコマンドの代わり: final/ に書く（それ以外の変更は反映しない）。
    (experiment_dir / "final" / "1").mkdir(parents=True)
    (experiment_dir / "final" / "1" / "final_evaluation.json").write_bytes(b'{"artificial": 2}')
    (experiment_dir / "experiment_outcome.json").write_bytes(b"changed in the copy")
    result = setup.close()
    assert result is not None and result.written == 1
    objects = setup.research.objects
    assert objects[f"{PREFIX}/final/1/final_evaluation.json"][0] == b'{"artificial": 2}'
    assert (
        objects[f"{PREFIX}/experiment_outcome.json"][0]
        == VERSION_FILES[f"{PREFIX}/experiment_outcome.json"]
    )
    for path in setup.sealed_paths():
        assert not path.exists()
    # 新しく作ったディレクトリは消え、元からあるものは残る。
    assert not (setup.snapshots / SNAPSHOT / "series-a" / "LEGACY_HOLDOUT").exists()
    assert not (setup.repo / SWAP_TABLES_DIRECTORY).exists()
    assert (setup.snapshots / SNAPSHOT / "manifest.json").is_file()
    assert (
        setup.snapshots / SNAPSHOT / "series-a" / "RESEARCH_HISTORY" / "part-0.parquet"
    ).is_file()
    assert not setup.work_root.exists()
    assert not setup.record.exists() and not setup.plan.exists()


def test_a_local_file_that_was_already_there_is_kept(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    existing = setup.sealed_paths()[0]
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"already here before the copy")
    setup.open()
    record = CopyRecord.load(setup.record)
    assert record is not None and str(existing) not in record.sealed
    setup.close()
    assert existing.read_bytes() == b"already here before the copy"
    assert not setup.sealed_paths()[1].exists()


def test_unreachable_reflection_removes_the_sealed_copy_first_and_resumes(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    experiment_dir = setup.open()
    (experiment_dir / "final" / "1").mkdir(parents=True)
    (experiment_dir / "final" / "1" / "permit.json").write_bytes(b"{}")
    setup.research.fail("put_object")
    with pytest.raises(StoreUnavailable):
        setup.close()
    for path in setup.sealed_paths():
        assert not path.exists()  # 届かなくても封印の写しは消えている
    assert setup.record.exists() and setup.work_root.exists()
    setup.close()
    assert f"{PREFIX}/final/1/permit.json" in setup.research.objects
    assert not setup.record.exists() and not setup.work_root.exists()


def test_a_changed_master_is_a_conflict_and_keeps_the_working_copy(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    experiment_dir = setup.open()
    (experiment_dir / "final" / "1").mkdir(parents=True)
    (experiment_dir / "final" / "1" / "permit.json").write_bytes(b"{}")
    memory_store(setup.research).write(f"{PREFIX}/analysis.md", b"someone else wrote")
    with pytest.raises(VersionDirConflict):
        setup.close()
    assert f"{PREFIX}/final/1/permit.json" not in setup.research.objects
    for path in setup.sealed_paths():
        assert not path.exists()
    assert setup.work_root.exists() and setup.record.exists()


def test_a_stale_plan_from_an_earlier_copy_is_not_reused(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    experiment_dir = setup.open()
    (experiment_dir / "final" / "1").mkdir(parents=True)
    (experiment_dir / "final" / "1" / "permit.json").write_bytes(b"{}")
    memory_store(setup.research).write(f"{PREFIX}/analysis.md", b"someone else wrote")
    with pytest.raises(VersionDirConflict):
        setup.close()
    assert setup.plan.exists()
    # 人間が調べて写しを片づけた後、もう一度取ってきて最終検証をやり直した。
    discard_copy(setup.record, setup.work_parent)
    experiment_dir = setup.open()
    (experiment_dir / "final" / "2").mkdir(parents=True)
    (experiment_dir / "final" / "2" / "permit.json").write_bytes(b"{}")
    result = setup.close()
    assert result is not None and result.written == 1
    assert f"{PREFIX}/final/2/permit.json" in setup.research.objects
    assert f"{PREFIX}/final/1/permit.json" not in setup.research.objects


class _FailSecond:
    """2 つ目の取り寄せで切れる口（封印のファイルを 1 つ置いた後に失敗する）。"""

    def __init__(self, inner: StoreDownloader) -> None:
        self.inner = inner
        self.count = 0

    def list(self, prefix: str) -> Any:
        return self.inner.list(prefix)

    def download(self, key: str, path: Path) -> int:
        self.count += 1
        if self.count == 2:
            raise StoreUnavailable("偽物: 途中で切れた")
        return self.inner.download(key, path)


def test_a_failure_while_fetching_leaves_nothing_behind(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    setup.reader = lambda: _FailSecond(StoreDownloader(memory_store(setup.sealed)))  # type: ignore[method-assign,assignment,return-value]
    with pytest.raises(StoreUnavailable):
        setup.open()
    for path in setup.sealed_paths():
        assert not path.exists()
    assert not setup.work_root.exists() and not setup.record.exists()
    assert (setup.snapshots / SNAPSHOT / "manifest.json").is_file()
    assert (setup.snapshots / SNAPSHOT / "series-a" / "RESEARCH_HISTORY").is_dir()


def test_a_missing_candidate_run_is_a_tool_failure_before_any_sealed_file(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    setup.research.objects.pop(f"runs/{RUN}/manifest.json")
    with pytest.raises(ToolFailure, match="run の詳細"):
        setup.open()
    assert not setup.sessions
    assert not setup.work_root.exists() and not setup.record.exists()


def test_not_enough_space_fetches_nothing(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    seen: list[int] = []

    def space(total: int) -> bool:
        seen.append(total)
        return False

    with pytest.raises(NotEnoughSpace):
        setup.open(space=space)
    sizes = sum(len(RUN_FILES[key]) for key in RUN_FILES) + len(ART) * (1 + 2 + 3)
    assert seen == [sizes]
    for path in setup.sealed_paths():
        assert not path.exists()
    assert not setup.work_root.exists() and not setup.record.exists()


def test_a_tampered_record_cannot_delete_outside_the_copy_places(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    setup.open()
    data = json.loads(setup.record.read_text(encoding="utf-8"))
    outside = tmp_path / "elsewhere.txt"
    outside.write_bytes(b"keep")
    data["sealed"][str(outside)] = 4
    setup.record.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ToolFailure):
        remove_sealed(setup.record)
    assert outside.read_bytes() == b"keep"


# --- 実行器の流れ（place: aws のカードの C12） -----------------------------------------------


def _final_world(tmp_path: Path) -> tuple[AwsWorld, MemoryS3, list[str]]:
    world = _aws_card(tmp_path, "C12", reservations=["final"])
    for key, data in {**VERSION_FILES, **RUN_FILES}.items():
        world.put(key, data)
    sealed = _sealed_client()
    sessions: list[str] = []

    def reader(name: str) -> StoreDownloader:
        sessions.append(name)
        return StoreDownloader(memory_store(sealed))

    rig = world.rig
    assert rig.cloud is not None
    rig.cloud = CloudPorts(
        settings=rig.cloud.settings, machines=rig.cloud.machines, final_reader=reader
    )
    rig.evaluation.run_ids = lambda path: (RUN,)  # type: ignore[method-assign,assignment]
    return world, sealed, sessions


def _sealed_on_mac(world: AwsWorld) -> list[Path]:
    snapshots = world.rig.paths.snapshots
    return [
        path
        for path in (*snapshots.rglob("*.parquet"), *world.rig.world.repo.rglob("table.csv"))
        if path.is_file()
    ]


def test_an_aws_card_runs_its_final_validation_on_the_mac_with_the_copies(
    tmp_path: Path,
) -> None:
    world, sealed, sessions = _final_world(tmp_path)
    rig = world.rig
    rig.step()
    proc = rig.procs.by_kind("final-validate")
    command = proc["command"]
    experiment_dir = Path(command[command.index("--experiment-dir") + 1])
    work_root = tmp_path / "workcopy" / "private" / f"{CARD_ID}--final"
    assert experiment_dir == work_root / PREFIX
    assert command[command.index("--snapshots") + 1] == str(rig.paths.snapshots)
    assert command[command.index("--repo-root") + 1] == str(rig.world.repo)
    assert command[command.index("--out") + 1] == str(rig.world.repo)
    assert proc["cwd"] == rig.world.repo
    assert len(_sealed_on_mac(world)) == 3
    assert sessions == [f"odyssey-final-{CARD_ID}"] * 2
    assert not world.machines.launched  # 計算機は起こさない（決定 14）
    assert rig.card(CARD_ID)["procs"]["final"]["slots"] == 1  # Mac の枠を使う
    # 最終検証のコマンドの代わり: final/ を書き、台帳の行を主の作業木に足して終わる。
    (experiment_dir / "final" / "1").mkdir(parents=True)
    (experiment_dir / "final" / "1" / "final_evaluation.json").write_bytes(b'{"artificial": 3}')
    (rig.world.repo / FINAL).write_bytes(final_ledger(rig.world.repo / "tmp", 1))
    rig.procs.finish("final-validate", 0)
    rig.step()
    assert _sealed_on_mac(world) == []
    assert not work_root.exists()
    assert f"{PREFIX}/final/1/final_evaluation.json" in world.client.objects
    for _ in range(3):
        rig.step()
    assert world.phase() == "C14"
    assert rig.card(CARD_ID)["outcome"] == "FINAL_VALIDATED"
    assert not (rig.paths.cloud_dir / "final_copy" / f"{CARD_ID}.json").exists()
    assert sealed.operations() <= READ_OPERATIONS


def test_the_sealed_copy_goes_when_the_process_ends_even_if_s3_is_unreachable(
    tmp_path: Path,
) -> None:
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    rig.step()
    experiment_dir = Path(
        rig.procs.by_kind("final-validate")["command"][
            rig.procs.by_kind("final-validate")["command"].index("--experiment-dir") + 1
        ]
    )
    (experiment_dir / "final" / "1").mkdir(parents=True)
    (experiment_dir / "final" / "1" / "permit.json").write_bytes(b"{}")
    rig.procs.finish("final-validate", 8)  # 状態 A（消費の前に止まった）
    world.client.fail("put_object", times=50)
    rig.step()
    assert _sealed_on_mac(world) == []  # 届かなくても封印の写しは消える
    assert "final" in rig.card(CARD_ID)["procs"]  # 反映を待つ（処理の印を残す）
    assert world.reasons() == []
    world.client.faults.clear()
    rig.step()
    assert f"{PREFIX}/final/1/permit.json" in world.client.objects
    # 状態 A は 1 回やり直す（いまの規則）: 同じ 1 歩で写しを取り直して 2 回目を起動した。
    assert world.phase() == "C12"
    assert rig.card(CARD_ID)["procs"]["final"]["attempt"] == 2
    assert len(_sealed_on_mac(world)) == 3


def test_a_copy_left_by_a_stopped_runner_is_removed_by_the_next_step(tmp_path: Path) -> None:
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    runner = rig.runner()
    from tools.ops.research_runner.runner import _Context
    from tools.ops.research_runner.state import GlobalState, StateStore

    card = StateStore(rig.paths.state_dir).load_card(CARD_ID)
    ctx = _Context(state=GlobalState(), cards={CARD_ID: card}, now=rig.clock.now(), origin="")
    assert runner._open_final_copy(ctx, card) is not None  # noqa: SLF001
    assert len(_sealed_on_mac(world)) == 3
    # 起動の前に実行器が止まった（処理の印が無い）。主の作業木が直るまで起動しない。
    rig.world.main_clean = False
    rig.step()
    assert _sealed_on_mac(world) == []
    assert not (rig.paths.cloud_dir / "final_copy" / f"{CARD_ID}.json").exists()
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--final").exists()


def test_unreachable_while_fetching_waits_without_a_copy(tmp_path: Path) -> None:
    world, sealed, _ = _final_world(tmp_path)
    sealed.fail("get_object")
    world.rig.step()
    assert _sealed_on_mac(world) == []
    assert world.reasons() == [] and world.phase() == "C12"
    assert not world.rig.procs.spawned
    world.rig.step()
    assert world.rig.procs.by_kind("final-validate")


def test_too_little_disk_stops_the_card_without_fetching(tmp_path: Path) -> None:
    world, _, sessions = _final_world(tmp_path)
    world.rig.system.disk = 25 * 1000**3 + 4 * 1000**3  # 下限 ＋ 最終検証の見込みちょうど
    world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"]
    assert _sealed_on_mac(world) == []
    assert not world.rig.procs.spawned
    assert len(sessions) == 1  # 一覧だけ（取り寄せの名乗りはしない）


def test_a_mac_card_final_validation_is_unchanged(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    from tests.fixtures.research_runner import _inject

    _inject(rig, "C12", reservations=["final"])
    rig.step()
    command = rig.procs.by_kind("final-validate")["command"]
    assert command[command.index("--experiment-dir") + 1] == str(
        rig.paths.version_dir(EXPERIMENT, 2)
    )
    assert not (rig.paths.cloud_dir / "final_copy").exists()


def test_the_compute_setting_still_ships_with_mac() -> None:
    data = yaml.safe_load((ROOT / "configs" / "runner" / "compute.yaml").read_text("utf-8"))
    assert data["place"] == "mac"


def test_the_cli_builds_the_final_copy_ports_without_calling_aws(tmp_path: Path) -> None:
    from tools.ops.research_runner.cli import cloud_ports
    from tools.ops.research_runner.compute import parse_compute
    from tools.ops.research_runner.runner import Paths

    data = yaml.safe_load((ROOT / "configs" / "runner" / "compute.yaml").read_text("utf-8"))
    data["place"] = "aws"
    data["aws"]["research_bucket"] = "odyssey-research"
    paths = Paths(repo=tmp_path, exec_worktree=tmp_path / "exec", snapshots=tmp_path / "s")
    _, cloud = cloud_ports(parse_compute(data), paths)
    assert cloud is not None and cloud.final_reader is not None
    assert isinstance(cloud.research_reader, S3Downloader)
    assert cloud.research_reader.bucket == "odyssey-research"
    reader = cloud.final_reader(session_name(CARD_ID))
    assert isinstance(reader, S3Downloader) and reader.bucket == "odyssey-research"
    # 作るだけでは client を作らない（名乗りも AWS の呼び出しもしない）。
    assert cloud.research_reader._client is None and reader._client is None  # noqa: SLF001


def test_the_sealed_copy_goes_even_when_the_step_cannot_reach_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取得（通信）が失敗して 1 歩が途中で終わっても、終わった処理の封印の写しは消える
    （Codex 1 巡目）。"""
    from tests.fixtures.research_runner import FakeGit

    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    rig.step()
    assert len(_sealed_on_mac(world)) == 3

    def offline(self: FakeGit) -> None:
        raise ToolFailure("偽物: GitHub に届かない")

    monkeypatch.setattr(FakeGit, "fetch", offline)
    with pytest.raises(ToolFailure):
        rig.step()
    assert len(_sealed_on_mac(world)) == 3  # 走っている処理の写しは消さない
    rig.procs.finish("final-validate", 1)
    with pytest.raises(ToolFailure):
        rig.step()
    assert _sealed_on_mac(world) == []


def test_only_one_final_validation_shares_the_sealed_place(tmp_path: Path) -> None:
    """ほかのカードの写しの控えがある間は、最終検証を起動しない（Codex 1 巡目）。"""
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    other = rig.paths.cloud_dir / "final_copy" / "h-other-card.json"
    other.parent.mkdir(parents=True)
    other.write_text("{}", encoding="utf-8")
    notes = rig.step()
    assert not rig.procs.spawned
    assert _sealed_on_mac(world) == []
    assert any("片づくのを待つ" in note for note in notes)
    other.unlink()
    rig.step()
    assert rig.procs.by_kind("final-validate")


def test_a_running_final_validation_keeps_its_sealed_copy(tmp_path: Path) -> None:
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    for _ in range(4):
        rig.step()
    assert len(_sealed_on_mac(world)) == 3  # 走っている間は消さない
