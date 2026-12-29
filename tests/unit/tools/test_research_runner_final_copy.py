"""AWS のカードの最終検証の作業用の写し（D37 §5.3.4・§12 の順 8、決定 14・15、ADR-0050 第2項の 3。
実装 PR 8）。

AWS を呼ばない。偽物の S3（`MemoryS3`）と偽物の STS と、人工のバイト列のファイルだけを使う（封印の
データ・2024 年以降の値は使わない・開かない）。確かめること:

- 封印のデータは、最終検証の読み手の口（別の偽物の S3。研究の保存先の口とは別の名乗り）から、最終
  検証のコマンドが読む手元の場所にファイルのまま置かれ、版管理のファイル・元からある手元のファイルは
  取ってこない・上書きしない・消さない。
- 最終検証が終わったら、封印の写しを消し（手元だけ。届かなくても消す）、`final/` だけを正本に
  反映し、作業用の写しを消す。消すのは記録に書いた物だけ。
- 途中で失敗したら、取ってきた物をすべて消す。Voyager Research Engine が途中で止まった写しは、
  次の 1 歩が消す。
- Voyager Research Engine の流れ（`place: aws` のカードの C12）: Mac の枠で最終検証を起動し、
  終わったら後始末してから
  いまの記録の PR へ進む。Mac のカードの最終検証は変わらない。
- 前の試みの run の詳細（`final/<実行>/attempts/`）は正本に戻さず、主の worktree に移して残す。別の
  ディスクでも、途中で止まっても、S3 に上がらず・二重に消えない（D37 第0.1節 31 の A）。
- 止まりの問い・カードの理由に、封印の物の名前と大きさが出ない（件数だけ。D37 第0.1節 31 の B）。
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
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
from tools.ops.research_runner import final_copy
from tools.ops.research_runner.final_copy import (
    ATTEMPTS_DIRECTORY,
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
    diagnosis_of,
    discard_copy,
    open_copy,
    remove_sealed,
    sealed_places,
    session_name,
)
from tools.ops.research_runner.reflect import VersionDirConflict
from tools.ops.research_runner.runner import CloudPorts
from tools.ops.research_runner.store import StoreUnavailable, VersionDir, version_prefix

pytestmark = pytest.mark.repo_inputs(
    "docs/data/oanda_mt5_full_fetch_2026-10-16/",
    "docs/design/counting_rules/",
    "docs/design/time_rules/",
)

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
            keep_root=self.repo,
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
    # 研究の保存先の口は封印の接頭辞を読まない。読み手の口は封印の接頭辞だけを読む。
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


# --- Voyager Research Engine の流れ（place: aws のカードの C12） ----------------------------------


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
    # 最終検証のコマンドの代わり: final/ を書き、台帳の行を主の worktree に足して終わる。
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
    # 起動の前に Voyager Research Engine が止まった（処理の印が無い）。
    # 主の worktree が直るまで起動しない。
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


def test_the_compute_setting_ships_with_auto_and_a_research_bucket() -> None:
    """出荷ファイルは `place: auto`（D40 §8.2 の実装 PR 5。AWS に回ったカードの最終検証の写しは
    いまどおり研究の保存先から読む）で、研究の保存先の名前がある
    （D37 §5.7 の切り替えの手順 3）。"""
    data = yaml.safe_load((ROOT / "configs" / "runner" / "compute.yaml").read_text("utf-8"))
    assert data["place"] == "auto"
    assert data["auto"] == {"rule": "aws_first"}
    bucket = data["aws"]["research_bucket"]
    assert isinstance(bucket, str)
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket)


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
    assert len(_sealed_on_mac(world)) == 3  # 実行中の処理の写しは消さない
    rig.procs.finish("final-validate", 1)
    with pytest.raises(ToolFailure):
        rig.step()
    assert _sealed_on_mac(world) == []


def test_only_one_final_validation_shares_the_sealed_place(tmp_path: Path) -> None:
    """ほかのカードの写しの記録がある間は、最終検証を起動しない（Codex 1 巡目）。"""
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
    assert len(_sealed_on_mac(world)) == 3  # 実行されている間は消さない


# --- 前の試みの run の詳細は Mac に残す（D37 第0.1節 31 の A） ----------------------------------

RUN_A = "8" * 64
RUN_B = "9" * 64


def _write_attempt(experiment_dir: Path, attempt: int, run_id: str) -> dict[str, bytes]:
    """最終検証のコマンドの代わり: やり直しで前の試みの途中の run を `attempts/<n>/runs/` へ退け、
    `final/1/` に写しの記録と試みの記録を書く（人工のバイト列）。版のディレクトリからの相対の名前を
    返す。"""
    files = {
        f"final/1/{ATTEMPTS_DIRECTORY}/{attempt}/runs/{run_id}/config.json": b'{"partial": 1}\n',
        f"final/1/{ATTEMPTS_DIRECTORY}/{attempt}/runs/{run_id}/trace/part-0.parquet": ART * 5,
    }
    for name, data in files.items():
        (experiment_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (experiment_dir / name).write_bytes(data)
    (experiment_dir / "final" / "1" / "permit.json").write_bytes(b"{}")
    with (experiment_dir / "final" / "1" / "attempts.jsonl").open("ab") as handle:
        handle.write(b'{"event": "STARTED", "attempt": %d}\n' % (attempt + 1))
    return files


def _no_attempts_in_s3(setup: _Setup) -> bool:
    return not any(f"/{ATTEMPTS_DIRECTORY}/" in key for key in setup.research.objects)


def test_the_attempts_directory_matches_the_final_command() -> None:
    from odyssey_fx.app.final_validation_records import ATTEMPTS_DIRECTORY as used_by_final

    assert used_by_final == ATTEMPTS_DIRECTORY


def test_attempt_run_details_stay_on_the_mac_and_are_not_reflected(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    experiment_dir = setup.open()
    files = _write_attempt(experiment_dir, 1, RUN_A)
    result = setup.close()
    # S3 には final/ の記録だけ。前の試みの run の詳細は上げない。
    assert result is not None and result.written == 2
    assert f"{PREFIX}/final/1/permit.json" in setup.research.objects
    assert f"{PREFIX}/final/1/attempts.jsonl" in setup.research.objects
    assert _no_attempts_in_s3(setup)
    assert not any(
        op == "put_object" and "attempts/" in str(kw.get("Key")) for op, kw in setup.research.calls
    )
    # Mac の主の worktree の同じ場所（Mac のカードと同じ形）に残る。作業用の写しは消える。
    for name, data in files.items():
        assert (setup.repo / PREFIX / name).read_bytes() == data
    assert not setup.work_root.exists() and not setup.record.exists()


def test_a_second_retry_keeps_both_attempts_on_the_mac(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    first = _write_attempt(setup.open(), 1, RUN_A)
    setup.close()
    # 2 回目のやり直し: 正本の final/ を取ってきた写しに、試み 2 の途中の run が退けられる。
    experiment_dir = setup.open()
    assert not (experiment_dir / "final" / "1" / ATTEMPTS_DIRECTORY).exists()  # S3 に無い
    second = _write_attempt(experiment_dir, 2, RUN_B)
    setup.close()
    assert _no_attempts_in_s3(setup)
    for name, data in {**first, **second}.items():
        assert (setup.repo / PREFIX / name).read_bytes() == data
    assert not setup.work_root.exists() and not setup.record.exists()


def _cross_device(monkeypatch: pytest.MonkeyPatch, work_root: Path) -> None:
    """作業用の写しから外への名前の付け替えを、別のディスクとして断る。"""
    real = os.rename

    def rename(source: Any, target: Any) -> None:
        if Path(source).is_relative_to(work_root) and not Path(target).is_relative_to(work_root):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(source, target)

    monkeypatch.setattr(os, "rename", rename)


def test_attempts_are_kept_across_disks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = _Setup(tmp_path)
    files = _write_attempt(setup.open(), 1, RUN_A)
    _cross_device(monkeypatch, setup.work_root)
    setup.close()
    for name, data in files.items():
        assert (setup.repo / PREFIX / name).read_bytes() == data
    kept = setup.repo / PREFIX / "final" / "1" / ATTEMPTS_DIRECTORY
    assert not [path for path in kept.iterdir() if path.name.startswith(".")]  # 一時名を残さない
    assert _no_attempts_in_s3(setup)
    assert not setup.work_root.exists()


def test_a_stop_after_copying_removes_the_source_once_and_keeps_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写し終えて元を消す前に止まった: 次の 1 歩は元を消すだけ（残す先は消さない・写し
    直さない）。"""
    setup = _Setup(tmp_path)
    files = _write_attempt(setup.open(), 1, RUN_A)
    _cross_device(monkeypatch, setup.work_root)
    real = final_copy._remove_tree  # noqa: SLF001
    stopped: list[Path] = []

    def stop_once(path: Path) -> None:
        if path.is_relative_to(setup.work_root) and not stopped:
            stopped.append(path)
            raise KeyboardInterrupt  # Voyager Research Engine が止まった
        real(path)

    monkeypatch.setattr(final_copy, "_remove_tree", stop_once)
    with pytest.raises(KeyboardInterrupt):
        setup.close()
    record = CopyRecord.load(setup.record)
    assert record is not None and record.kept == [f"final/1/{ATTEMPTS_DIRECTORY}/1"]
    assert _no_attempts_in_s3(setup)
    assert setup.work_root.exists()
    setup.close()
    for name, data in files.items():
        assert (setup.repo / PREFIX / name).read_bytes() == data
    assert _no_attempts_in_s3(setup)
    assert not setup.work_root.exists() and not setup.record.exists()


def test_a_half_copy_from_a_stopped_step_is_redone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写しかけ（一時名）で止まった: 次の 1 歩は一時名を消して写し直す（元はそのまま）。"""
    setup = _Setup(tmp_path)
    files = _write_attempt(setup.open(), 1, RUN_A)
    _cross_device(monkeypatch, setup.work_root)
    target = setup.repo / PREFIX / "final" / "1" / ATTEMPTS_DIRECTORY / "1"
    half = target.parent / ".1.final-keep-tmp"
    half.mkdir(parents=True)
    (half / "broken").write_bytes(b"half")
    setup.close()
    for name, data in files.items():
        assert (setup.repo / PREFIX / name).read_bytes() == data
    assert not half.exists() and not (target / "broken").exists()


def test_an_existing_attempt_at_the_keep_place_stops_without_moving_or_deleting(
    tmp_path: Path,
) -> None:
    setup = _Setup(tmp_path)
    experiment_dir = setup.open()
    files = _write_attempt(experiment_dir, 1, RUN_A)
    existing = setup.repo / PREFIX / "final" / "1" / ATTEMPTS_DIRECTORY / "1" / "mine.txt"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"already on the mac")
    with pytest.raises(ToolFailure, match="既にある"):
        setup.close()
    assert existing.read_bytes() == b"already on the mac"
    for name, data in files.items():
        assert (experiment_dir / name).read_bytes() == data  # 写しも残す
    assert f"{PREFIX}/final/1/permit.json" not in setup.research.objects  # 反映の前に止まる
    for path in setup.sealed_paths():
        assert not path.exists()  # 封印の写しは先に消えている


def test_unreachable_reflection_keeps_attempts_on_the_mac_first(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    files = _write_attempt(setup.open(), 1, RUN_A)
    setup.research.fail("put_object")
    with pytest.raises(StoreUnavailable):
        setup.close()
    for name, data in files.items():
        assert (setup.repo / PREFIX / name).read_bytes() == data  # 通信の前に移した
    setup.close()
    assert f"{PREFIX}/final/1/permit.json" in setup.research.objects
    assert _no_attempts_in_s3(setup)
    for name, data in files.items():
        assert (setup.repo / PREFIX / name).read_bytes() == data
    assert not setup.work_root.exists() and not setup.record.exists()


def test_an_aws_card_retry_keeps_the_attempt_in_the_main_worktree(tmp_path: Path) -> None:
    """Voyager Research Engine の流れ: やり直しの最終検証が退けた前の試みの run の詳細は、
    主の worktree に残る。"""
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    rig.step()
    command = rig.procs.by_kind("final-validate")["command"]
    experiment_dir = Path(command[command.index("--experiment-dir") + 1])
    files = _write_attempt(experiment_dir, 1, RUN_A)
    rig.procs.finish("final-validate", 8)
    rig.step()
    for name, data in files.items():
        assert (rig.world.repo / PREFIX / name).read_bytes() == data
    assert not any(f"/{ATTEMPTS_DIRECTORY}/" in key for key in world.client.objects)
    assert f"{PREFIX}/final/1/permit.json" in world.client.objects


# --- 止まりの問いに封印の物の名前と大きさを出さない（D37 第0.1節 31 の B） ------------------------

#: 封印の物の名前に入る文字（snapshot・スワップの版の識別子、区分・ファイルの名前）。
_SEALED_WORDS = (
    "sealed/",
    SNAPSHOT,
    SWAP,
    "LEGACY_HOLDOUT",
    "FORWARD_HOLDOUT",
    "table.csv",
    "part-0.parquet",
)


def _shows_no_sealed_name(text: str) -> bool:
    return not any(word in text for word in _SEALED_WORDS)


class _FailWithName:
    """取り寄せで、物の名前と大きさを含む文で失敗する口。"""

    def __init__(self, inner: StoreDownloader, error: type[ToolFailure]) -> None:
        self.inner = inner
        self.error = error

    def list(self, prefix: str) -> Any:
        return self.inner.list(prefix)

    def download(self, key: str, path: Path) -> int:
        raise self.error(f"{key}: 大きさ 987654 の取り寄せに失敗")


@pytest.mark.parametrize("error", [StoreUnavailable, ToolFailure])
def test_sealed_fetch_failures_show_counts_only(tmp_path: Path, error: type[ToolFailure]) -> None:
    setup = _Setup(tmp_path)
    setup.reader = lambda: _FailWithName(StoreDownloader(memory_store(setup.sealed)), error)  # type: ignore[method-assign,assignment,return-value]
    with pytest.raises(ToolFailure) as caught:
        setup.open()
    text = str(caught.value)
    assert _shows_no_sealed_name(text) and "987654" not in text
    assert "封印の物 3 件のうち 1 件目" in text
    # 種類は保つ（届かないは待つ、ほかはツールの失敗）。名前と大きさは診断にだけ残る。
    assert isinstance(caught.value, StoreUnavailable) == (error is StoreUnavailable)
    assert SEALED_PART in diagnosis_of(caught.value) or "sealed/" in diagnosis_of(caught.value)
    assert "987654" in diagnosis_of(caught.value)


def test_not_enough_space_shows_counts_only(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    with pytest.raises(NotEnoughSpace) as caught:
        setup.open(space=lambda total: False)
    total = sum(len(RUN_FILES[key]) for key in RUN_FILES) + len(ART) * (1 + 2 + 3)
    assert str(total) not in str(caught.value)
    assert "候補の run の詳細 2 件と封印の物 3 件" in str(caught.value)
    assert str(total) in diagnosis_of(caught.value)


def test_a_tampered_record_names_no_sealed_file_in_the_failure(tmp_path: Path) -> None:
    setup = _Setup(tmp_path)
    setup.open()
    data = json.loads(setup.record.read_text(encoding="utf-8"))
    data["sealed"][str(tmp_path / SNAPSHOT / "LEGACY_HOLDOUT" / "part-0.parquet")] = 4
    setup.record.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ToolFailure) as caught:
        remove_sealed(setup.record)
    assert _shows_no_sealed_name(str(caught.value))
    assert "LEGACY_HOLDOUT" in diagnosis_of(caught.value)
    for path in setup.sealed_paths():
        assert path.exists()  # 何も消していない


def _issue_texts(world: AwsWorld) -> list[str]:
    issues = [f"{issue.title}\n{issue.body}" for issue in world.rig.world.issues.values()]
    details = [str(item.get("detail", "")) for item in world.rig.card(CARD_ID)["reasons"]]
    return issues + details


def test_a_stop_for_too_little_disk_asks_without_sealed_names_or_sizes(tmp_path: Path) -> None:
    world, _, _ = _final_world(tmp_path)
    world.rig.system.disk = 25 * 1000**3 + 4 * 1000**3
    notes = world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"]
    texts = _issue_texts(world)
    assert texts and all(_shows_no_sealed_name(text) for text in texts)
    total = sum(len(RUN_FILES[key]) for key in RUN_FILES) + len(ART) * (1 + 2 + 3)
    assert all(str(total) not in text for text in texts)
    assert any("封印の物 3 件" in text for text in texts)
    # 大きさの診断は Mac の中の 1 歩のログ（Voyager Research Engine の出力）にだけ書く。
    assert any("Mac の中だけ" in note and str(total) in note for note in notes)


def test_a_sealed_fetch_unreachable_for_six_hours_stops_without_sealed_names(
    tmp_path: Path,
) -> None:
    world, sealed, _ = _final_world(tmp_path)
    sealed.fail("get_object", times=10)
    notes = [*world.rig.step(), *world.rig.step(minutes=6 * 60 + 5)]
    assert world.reasons() == ["TOOL_FAILURE"]
    assert _sealed_on_mac(world) == []
    texts = _issue_texts(world)
    assert texts and all(_shows_no_sealed_name(text) for text in texts)
    assert all(_shows_no_sealed_name(note) for note in notes if "Mac の中だけ" not in note)
    assert any("Mac の中だけ" in note and "sealed/" in note for note in notes)


# --- 作業用の写しの保存先は主の worktree と同じディスク（D37 第0.1節 31 の D） --------------------


def _other_disk(monkeypatch: pytest.MonkeyPatch, other: Path) -> None:
    """`other` の下だけを別のディスクとして扱う（ディスクの番号の比べを差し替える）。"""
    real = final_copy.device_of

    def device(path: Path) -> int:
        return -1 if path.expanduser().absolute().is_relative_to(other) else real(path)

    monkeypatch.setattr(final_copy, "device_of", device)


def test_same_disk_check_passes_on_one_disk_and_reads_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    work = tmp_path / "workcopy" / "private"
    final_copy.check_same_disk(work, repo)  # まだ無い保存先は、いちばん近いある親で比べる
    assert not work.exists()  # 何も作らない


def test_another_disk_is_a_plain_failure_without_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "workcopy" / "private"
    _other_disk(monkeypatch, tmp_path / "workcopy")
    with pytest.raises(final_copy.WorkcopyOnOtherDisk) as caught:
        final_copy.check_same_disk(work, tmp_path)
    assert "aws.workcopy_root" in str(caught.value) and "同じディスク" in str(caught.value)
    assert str(tmp_path) not in str(caught.value)
    assert str(work) in diagnosis_of(caught.value)


def test_an_aws_card_on_another_disk_stops_before_moving_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, sealed, sessions = _final_world(tmp_path)
    _other_disk(monkeypatch, tmp_path / "workcopy")
    world.client.calls.clear()
    notes = world.rig.step()
    assert world.reasons() == ["TOOL_FAILURE"]  # 1 回やり直しをせずに止めて問う
    assert not world.rig.procs.spawned
    assert sessions == [] and sealed.calls == []  # 封印の名乗りも一覧もしない
    # 候補の run の詳細を S3 から読まない（ほかの 1 歩の読み（研究の画面の写しなど）は変わらない）。
    assert not any(
        str(kwargs.get("Key", kwargs.get("Prefix", ""))).startswith(f"runs/{RUN}")
        for _, kwargs in world.client.calls
    )
    assert _sealed_on_mac(world) == []
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--final").exists()
    assert not (world.rig.paths.cloud_dir / "final_copy" / f"{CARD_ID}.json").exists()
    bodies = [issue.body for issue in world.rig.world.issues.values()]
    assert any("aws.workcopy_root" in body for body in bodies)  # 人間が読んで直し方が分かる
    assert all(str(tmp_path) not in body for body in bodies)
    assert any("Mac の中だけ" in note and "workcopy" in note for note in notes)


def test_an_aws_card_on_the_same_disk_goes_ahead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, _ = _final_world(tmp_path)
    checked: list[Path] = []
    real = final_copy.check_same_disk

    def spy(work: Path, repo: Path) -> None:
        checked.append(work)
        real(work, repo)

    monkeypatch.setattr(final_copy, "check_same_disk", spy)
    world.rig.step()
    assert checked == [tmp_path / "workcopy" / "private"]
    assert world.rig.procs.by_kind("final-validate")
    assert world.reasons() == []


def test_a_mac_card_does_not_check_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: Path) -> int:
        raise AssertionError("Mac のカードはディスクを比べない")

    monkeypatch.setattr(final_copy, "device_of", refuse)
    rig = make_rig(tmp_path)
    from tests.fixtures.research_runner import _inject

    _inject(rig, "C12", reservations=["final"])
    rig.step()
    assert rig.procs.by_kind("final-validate")


# --- 手元のファイルの操作の失敗はツールの失敗（1 歩を落とさない。設計適合レビューの直し） ---------


def _no_space_for_sealed(monkeypatch: pytest.MonkeyPatch, snapshots: Path) -> None:
    """封印の写しを書くとき（snapshot のルートディレクトリの下）だけ、
    ディスクが埋まった失敗にする。"""
    real = final_copy._replace_into  # noqa: SLF001

    def replace_into(path: Path, chunks: Any) -> int:
        if path.is_relative_to(snapshots):
            raise OSError(errno.ENOSPC, "No space left on device", str(path))
        return real(path, chunks)

    monkeypatch.setattr(final_copy, "_replace_into", replace_into)


def test_a_write_failure_while_fetching_sealed_is_a_tool_failure_without_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _Setup(tmp_path)
    _no_space_for_sealed(monkeypatch, setup.snapshots)
    with pytest.raises(final_copy.SealedFailure) as caught:
        setup.open()
    text = str(caught.value)
    assert _shows_no_sealed_name(text) and str(tmp_path) not in text
    assert "封印の物 3 件のうち 1 件目の取り寄せ" in text and "ENOSPC" in text
    assert str(setup.snapshots) in diagnosis_of(caught.value)
    for path in setup.sealed_paths():
        assert not path.exists()
    assert not setup.work_root.exists() and not setup.record.exists()


def test_an_aws_card_write_failure_stops_the_card_without_breaking_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, _ = _final_world(tmp_path)
    _no_space_for_sealed(monkeypatch, world.rig.paths.snapshots)
    notes = [*world.rig.step(), *world.rig.step()]  # 1 回やり直し → 止めて問う（落ちない）
    assert world.reasons() == ["TOOL_FAILURE"]
    assert not world.rig.procs.spawned
    assert _sealed_on_mac(world) == []
    assert not (tmp_path / "workcopy" / "private" / f"{CARD_ID}--final").exists()
    texts = _issue_texts(world)
    assert texts and all(_shows_no_sealed_name(text) for text in texts)
    assert all(str(tmp_path) not in text for text in texts)
    assert any("Mac の中だけ" in note and "No space left" in note for note in notes)


def _lock_dir(path: Path) -> Callable[[], None]:
    """ディレクトリの中を消せなくする（終わったら戻す関数を返す）。"""
    path.chmod(0o500)
    return lambda: path.chmod(0o700)


def test_an_unlink_failure_of_the_sealed_copy_is_a_tool_failure_without_names(
    tmp_path: Path,
) -> None:
    setup = _Setup(tmp_path)
    setup.open()
    unlock = _lock_dir(setup.sealed_paths()[0].parent)
    try:
        with pytest.raises(final_copy.SealedFailure) as caught:
            remove_sealed(setup.record)
    finally:
        unlock()
    text = str(caught.value)
    assert _shows_no_sealed_name(text) and str(tmp_path) not in text
    assert "封印の写し 3 件のうち" in text
    assert "LEGACY_HOLDOUT" in diagnosis_of(caught.value)
    record = CopyRecord.load(setup.record)
    assert record is not None and not record.sealed_removed  # 次の 1 歩でやり直す
    assert remove_sealed(setup.record) >= 1  # 戻れば消える
    for path in setup.sealed_paths():
        assert not path.exists()


def test_an_aws_card_unlink_failure_after_the_final_does_not_break_the_step(
    tmp_path: Path,
) -> None:
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    rig.step()
    locked = sorted(rig.paths.snapshots.rglob("LEGACY_HOLDOUT"))[0]
    rig.procs.finish("final-validate", 8)
    unlock = _lock_dir(locked)
    try:
        notes = [*rig.step(), *rig.step()]  # 落ちない
    finally:
        unlock()
    # 処理の印のあるカード: 後始末のツールの失敗（1 回やり直し → 止めて問う）。
    assert world.reasons() == ["TOOL_FAILURE"]
    texts = _issue_texts(world)
    assert texts and all(_shows_no_sealed_name(text) for text in texts)
    assert all(str(tmp_path) not in text for text in texts)
    assert all(_shows_no_sealed_name(note) for note in notes if "Mac の中だけ" not in note)
    assert any("封印の写し" in note and "消せない" in note for note in notes)
    rig.step()
    assert _sealed_on_mac(world) == []  # 戻れば次の 1 歩が消す


def test_a_failure_to_move_an_attempt_keeps_everything_and_reflects_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _Setup(tmp_path)
    experiment_dir = setup.open()
    files = _write_attempt(experiment_dir, 1, RUN_A)
    real = os.rename

    def refuse(source: Any, target: Any) -> None:
        if f"/{ATTEMPTS_DIRECTORY}/" in str(source):
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        real(source, target)

    monkeypatch.setattr(os, "rename", refuse)
    with pytest.raises(final_copy.LocalFailure) as caught:
        setup.close()
    assert str(tmp_path) not in str(caught.value) and "EACCES" in str(caught.value)
    assert str(tmp_path) in diagnosis_of(caught.value)
    for name, data in files.items():
        assert (experiment_dir / name).read_bytes() == data  # 元は残る
    assert f"{PREFIX}/final/1/permit.json" not in setup.research.objects  # 反映の前に止まる
    assert _no_attempts_in_s3(setup) and setup.record.exists()
    monkeypatch.setattr(os, "rename", real)
    setup.close()  # 次の 1 歩でやり直せる
    for name, data in files.items():
        assert (setup.repo / PREFIX / name).read_bytes() == data


def test_a_failure_to_remove_the_working_copy_keeps_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _Setup(tmp_path)
    setup.open()

    def refuse(path: Any, *args: Any, **kwargs: Any) -> None:
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    monkeypatch.setattr(shutil, "rmtree", refuse)
    with pytest.raises(final_copy.LocalFailure) as caught:
        setup.close()
    assert str(tmp_path) not in str(caught.value)
    assert setup.record.exists()  # 次の 1 歩が続きから消す
    for path in setup.sealed_paths():
        assert not path.exists()  # 封印の写しは先に消えている


# --- 封印の写しを消せないときは、どの写しも「1 回やり直し → 止めて問う」（D37 第0.1節 31 の E）


def _left_copy(world: AwsWorld) -> Path:
    """処理の印が無い写し（起動の前に Voyager Research Engine が止まった）を作り、
    封印の写しの 1 つの保存先を返す。"""
    rig = world.rig
    runner = rig.runner()
    from tools.ops.research_runner.runner import _Context
    from tools.ops.research_runner.state import GlobalState, StateStore

    card = StateStore(rig.paths.state_dir).load_card(CARD_ID)
    ctx = _Context(state=GlobalState(), cards={CARD_ID: card}, now=rig.clock.now(), origin="")
    assert runner._open_final_copy(ctx, card) is not None  # noqa: SLF001
    rig.world.main_clean = False  # 起動しない（主の worktree が直るまで待つ）
    return sorted(rig.paths.snapshots.rglob("LEGACY_HOLDOUT"))[0]


def test_an_unremovable_left_copy_stops_the_card_after_one_retry(tmp_path: Path) -> None:
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    unlock = _lock_dir(_left_copy(world))
    try:
        first = rig.step()  # 1 回目: 次の 1 歩でやり直す（問いはまだ）
        assert world.reasons() == []
        assert any("次の 1 歩でやり直す" in note for note in first)
        second = rig.step()  # 2 回目: カードを止めて問う（1 歩は落ちない）
        assert world.reasons() == ["TOOL_FAILURE"]
        rig.step()
        assert len(rig.world.issues) == 1  # 止まっている間は問いを重ねない
    finally:
        unlock()
    body = rig.world.issue_for("TOOL_FAILURE").body
    assert "封印のデータの写しが Mac に残っている" in body
    assert "封印の写し 3 件のうち" in body and "EACCES" in body
    assert _shows_no_sealed_name(body) and str(tmp_path) not in body
    texts = _issue_texts(world)
    assert all(_shows_no_sealed_name(text) and str(tmp_path) not in text for text in texts)
    assert all(_shows_no_sealed_name(note) for note in second if "Mac の中だけ" not in note)


def test_after_the_answer_a_removable_copy_lets_the_card_go_on(tmp_path: Path) -> None:
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    unlock = _lock_dir(_left_copy(world))
    try:
        rig.step()
        rig.step()
        assert world.reasons() == ["TOOL_FAILURE"]
    finally:
        unlock()
    assert _sealed_on_mac(world)  # 止まっている間も写しは残っている（問いで知らせた）
    rig.world.main_clean = True
    rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "1")  # 止まった段をやり直す
    for _ in range(3):
        rig.step()
    assert world.reasons() == []
    # 消せたので先へ進む: 写しを片づけて、取り直して最終検証を起動した。
    assert rig.procs.by_kind("final-validate")
    record = CopyRecord.load(rig.paths.cloud_dir / "final_copy" / f"{CARD_ID}.json")
    assert record is not None and record.ready


def test_after_the_answer_an_unremovable_copy_stops_again(tmp_path: Path) -> None:
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    unlock = _lock_dir(_left_copy(world))
    try:
        rig.step()
        rig.step()
        rig.world.main_clean = True
        rig.world.answer(rig.world.issue_for("TOOL_FAILURE").number, "1")
        for _ in range(3):
            rig.step()
        assert world.reasons() == ["TOOL_FAILURE"]  # まだ消せない: また止まる
        assert not rig.procs.spawned  # 封印の写しを残したまま先へ進まない
    finally:
        unlock()
    assert _sealed_on_mac(world)  # 消せなかった写しは残っている


def test_an_unreadable_record_asks_without_its_path(tmp_path: Path) -> None:
    """記録が読めない: 問いは出るが、文に Mac のパスが無い（パスは 1 歩のログの診断だけ）。"""
    world, _, _ = _final_world(tmp_path)
    rig = world.rig
    _left_copy(world)
    record = rig.paths.cloud_dir / "final_copy" / f"{CARD_ID}.json"
    record.write_text("{broken", encoding="utf-8")
    notes = [*rig.step(), *rig.step()]
    assert world.reasons() == ["TOOL_FAILURE"]
    body = rig.world.issue_for("TOOL_FAILURE").body
    assert "封印のデータの写しが Mac に残っている" in body and "記録を扱えない" in body
    texts = _issue_texts(world)
    assert all(str(tmp_path) not in text and str(record) not in text for text in texts)
    assert any("Mac の中だけ" in note and str(record) in note for note in notes)
