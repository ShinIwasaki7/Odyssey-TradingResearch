"""後から品質確認の条件違反と判定した閲覧の管理コマンド（`odyssey-fx gate judge-violation`）。

ADR-0035 第3項（判定の行・違反の範囲・消費の記録・commit と origin への push・やり直し）、第4項の
5・7（ロック・行の形）、ADR-0038 第8項の 3（ADR-0014 の消費遷移の直列化）。

**人工データと一時の git リポジトリだけ**を使う。封印の snapshot は、偽の MT5 の API（人工の価格）で
取得した原ファイルを受け入れ・分類して作る（`test_sealed_intake.py` の手順。モジュールで 1 回だけ
作り、テストごとに写す）。origin は一時ディレクトリの bare リポジトリで、実際の origin には触れない
（git の全体の設定も読まない）。2024 年以降の実際のデータ・旧 CSV は読まない。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from odyssey_fx.app.cli.main import main
from odyssey_fx.app.holdout_access_log import GitHoldoutAccessLog
from odyssey_fx.app.sealed_intake import existing_sealed_partitions, snapshot_sealed_partitions
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.application.ports import HoldoutAccessLog, HoldoutAccessLogStop
from odyssey_fx.marketdata.adapters.parquet_store import ParquetSnapshotStore
from odyssey_fx.marketdata.adapters.quality_access_log_store import QualityAccessLogFile
from odyssey_fx.marketdata.domain.access import AccessClass, HoldoutState
from odyssey_fx.marketdata.domain.quality_access import (
    PRE_PERMIT_MECHANISM,
    AccessPeriod,
    QualityAccessJudgment,
    QualityAccessLogContents,
    QualityAccessStart,
    QualityCheckKind,
    QualityOutputKind,
    QualityRecordKind,
    RawFileTarget,
    ToolRef,
)
from odyssey_fx.marketdata.domain.series import SeriesId
from odyssey_fx.marketdata.domain.snapshot import (
    LegacyAccessRecord,
    LegacyObservation,
    SealedInitialState,
    SeriesManifest,
)
from tests.fixtures.git_origin import isolate_git
from tests.fixtures.synthetic import market
from tests.fixtures.synthetic import snapshots as synthetic
from tests.integration.app.test_sealed_intake import (
    SPECS,
    _accept,
    _classify,
    _fetch,
    _pending,
    _repo,
)

pytestmark = pytest.mark.repo_inputs("docs/design/counting_rules/", "docs/design/time_rules/")

ROOT = Path(__file__).resolve().parents[3]
JUDGED_AT = "2026-11-20T03:00:00Z"
#: 人工の価格（画面出力・記録に現れないことを確かめる印）。
PRICES = tuple(spec[2] for spec in SPECS.values())
#: 何も書かずに止まったときも、画面の件数は本当の重なりを出す（確定済みの snapshot 1 つ・5 系列）。
STOPPED_COUNTS = (
    "違反の範囲に重なる封印の partition: 5（snapshot 1）。うち既に使用済み: 0\n"
    "消費の記録: この回に 0 / 5 件追記した（追記した snapshot: なし）\n"
)
NOT_ROOT = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root には権限の妨げが効かない"
)


# --- 一時の git リポジトリ ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """git の全体・システムの設定を読まず、一時の名前で commit する（実際の origin に触れない）。"""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _publish_repo(repo: Path, tmp_path: Path) -> Path:
    """`repo` を git の作業木にし、一時ディレクトリの bare の origin へ main を push する。"""
    assert tmp_path in repo.parents  # 一時ディレクトリの中だけで動かす
    if (repo / ".git").exists():  # 写した作業木の git を捨てて作り直す
        shutil.rmtree(repo / ".git")
    shutil.copy(ROOT / ".gitignore", repo / ".gitignore")
    _git(repo, "init", "--quiet")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "base")
    origin = tmp_path / "origin.git"
    if origin.exists():  # `_repo` が作った origin を作り直す
        shutil.rmtree(origin)
    subprocess.run(["git", "init", "--quiet", "--bare", str(origin)], check=True)
    _git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "--quiet", "origin", "main")
    return origin


def _origin_head(origin: Path) -> str:
    return _git(origin, "rev-parse", "refs/heads/main")


def _refuse(hook: Path, first: str = ":") -> Path:
    """git の hook で断る（人工）。origin の `pre-receive` は push を、手元の `pre-commit` は
    commit を断る。消せば通る。`first` は、断る直前に起こす出来事（sh の命令）。"""
    hook.write_text(f"#!/bin/sh\n{first}\nexit 1\n")
    hook.chmod(0o755)
    return hook


# --- 人工の封印の snapshot（モジュールで 1 回作る）-------------------------------------------


@pytest.fixture(scope="module")
def sealed_base(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """確定済みの封印の snapshot（USDJPY・前向きの封印の区分の 1 週・5 系列）を持つリポジトリ。"""
    work = tmp_path_factory.mktemp("sealed_base")
    with pytest.MonkeyPatch.context() as patch:
        isolate_git(patch, work / "githome")
        repo = _repo(work)
        copy = _fetch(repo, work)
        assert _accept(repo, copy) == 0
        (pending_dir,) = _pending(repo)
        assert _classify(repo, pending_dir.name, work) == 0
    shutil.rmtree(repo / "data" / "snapshots" / "_pending", ignore_errors=True)
    yield repo


def _sealed_repo(sealed_base: Path, tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    shutil.copytree(sealed_base, repo)
    return repo, _publish_repo(repo, tmp_path)


def _rows(repo: Path) -> QualityAccessLogContents:
    contents = QualityAccessLogFile(repo).read()
    assert isinstance(contents, QualityAccessLogContents)
    return contents


def _access_ids(repo: Path) -> list[str]:
    """受入れ・分類の閲覧の識別子（記録の順）。"""
    return [row.access_id for row in _rows(repo).rows if isinstance(row, QualityAccessStart)]


def _final(repo: Path) -> Path:
    (final,) = [p for p in (repo / "data" / "snapshots").iterdir() if not p.name.startswith("_")]
    return final


def _judge(repo: Path, access_id: str, *extra: str) -> int:
    return main(
        [
            "gate",
            "judge-violation",
            "--access-id",
            access_id,
            "--conditions",
            "1",
            "3",
            "--by",
            "人間",
            "--judged-at",
            JUDGED_AT,
            "--repo-root",
            str(repo),
            *extra,
        ]
    )


def _no_price(text: str) -> None:
    for price in PRICES:
        assert price not in text
    assert "157.4" not in text


def _snapshot_bytes(repo: Path) -> dict[str, bytes]:
    return {
        path.relative_to(repo).as_posix(): path.read_bytes()
        for path in sorted(repo.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(repo).parts
    }


def _retroactive_start(repo: Path, access_id: str, symbol: str) -> None:
    """原ファイルだけを対象にした、後から記録した開始の行（人工。ハッシュ無し）。"""
    row = QualityAccessStart(
        row_id=f"{access_id}-start",
        access_id=access_id,
        accessed_at=UtcTime.parse("2026-11-15T00:00:00Z"),
        tool=ToolRef(name="synthetic", version="1"),
        classes=frozenset({AccessClass.HOLDOUT_SINCE_2024}),
        period=AccessPeriod(start=UtcTime.parse("2024-01-01T00:00:00Z"), end=None),
        output_kinds=frozenset({QualityOutputKind.COUNTS}),
        permit_id=PRE_PERMIT_MECHANISM,
        targets=(
            RawFileTarget(location=f"data/raw/{symbol}.csv", sha256=None, symbol=Symbol(symbol)),
        ),
        check_kind=QualityCheckKind.AUDIT_COUNT,
        record_kind=QualityRecordKind.RETROACTIVE,
    )
    appended = QualityAccessLogFile(repo).append(row)
    assert appended == row


# --- 乾式実行 --------------------------------------------------------------------------


def test_the_dry_run_writes_nothing_and_prints_the_row_and_the_counts(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    before, head = _snapshot_bytes(repo), _git(repo, "rev-parse", "HEAD")
    capsys.readouterr()
    assert _judge(repo, accept_id, "--dry-run") == 0
    printed = capsys.readouterr().out
    assert "乾式実行" in printed
    assert '"row_kind":"JUDGMENT"' in printed and '"violated_conditions":[1,3]' in printed
    assert "違反の範囲に重なる封印の partition: 5（snapshot 1）" in printed
    assert "消費の記録を追記するもの（SEALED）: 5、既に使用済み（CONSUMED）: 0" in printed
    _no_price(printed)
    assert _snapshot_bytes(repo) == before
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)


# --- 判定の行・違反の範囲・消費の記録・commit と push ------------------------------------------


def test_a_raw_file_judgment_consumes_every_sealed_partition_of_the_symbol_and_pushes(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """受入れ（原ファイルが対象）の閲覧の違反判定: 銘柄の封印の区分の全体（仮置き S3-7）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    capsys.readouterr()
    assert _judge(repo, accept_id) == 0
    printed = capsys.readouterr().out
    _no_price(printed)
    assert "判定の行: この回に追記した" in printed
    assert "消費の記録: この回に 5 / 5 件追記した" in printed
    # 判定の行の形（ADR-0035 第4項の 7）。
    judgment = _rows(repo).rows[-1]
    assert isinstance(judgment, QualityAccessJudgment)
    assert judgment.access_id == accept_id
    assert judgment.violated_conditions == frozenset({1, 3})
    assert judgment.judged_by == "人間" and str(judgment.judged_at) == JUDGED_AT
    raw = json.loads((repo / "research/quality_access_log.jsonl").read_bytes().splitlines()[-1])
    assert set(raw) == {
        "access_id",
        "judged_at",
        "judged_by",
        "row_id",
        "row_kind",
        "schema_version",
        "violated_conditions",
    }
    assert raw["row_kind"] == "JUDGMENT" and raw["schema_version"] == 1
    # 消費の記録（版 1 の行。D09 §9.10.4・§9.10.13 の 1。理由 VIOLATION_JUDGMENT、許可の
    # 識別子の欄に判定の行の識別子、閲覧の識別子、候補と目的は空）。
    final = _final(repo)
    lines = [json.loads(line) for line in (final / "access_log.jsonl").read_text().splitlines()]
    assert len(lines) == 5 and {line["kind"] for line in lines} == {"CONSUMED"}
    assert {line["schema_version"] for line in lines} == {"1"}
    assert {line["reason"] for line in lines} == {"VIOLATION_JUDGMENT"}
    assert {line["permit_id"] for line in lines} == {judgment.row_id}
    assert {line["access_id"] for line in lines} == {accept_id}
    assert {line["purpose"] for line in lines} == {""}
    assert all(line["candidate"] == {} for line in lines)
    assert len({line["row_id"] for line in lines}) == 5
    assert {line["actor"] for line in lines} == {"人間"}
    states = existing_sealed_partitions(repo / "data" / "snapshots")
    assert len(states) == 5 and {item.state for item in states} == {HoldoutState.CONSUMED}
    # 変えた 2 つのファイルだけを 1 つの commit にし、origin の main へ push した。
    head = _git(repo, "rev-parse", "HEAD")
    assert head == _origin_head(origin)
    changed = _git(repo, "show", "--name-only", "--format=", head).splitlines()
    assert sorted(changed) == sorted(
        [
            "research/quality_access_log.jsonl",
            f"data/snapshots/{final.name}/access_log.jsonl",
        ]
    )
    assert _git(repo, "status", "--porcelain") == ""
    _no_price(_git(repo, "show", head))


def test_a_partition_judgment_consumes_the_same_series_and_overlapping_weeks(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """分類（partition が対象）の閲覧の違反判定: 同じ系列・重なる期間（ADR-0035 第3項）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    finalize_id = _access_ids(repo)[1]
    assert _judge(repo, finalize_id) == 0
    states = existing_sealed_partitions(repo / "data" / "snapshots")
    assert {item.state for item in states} == {HoldoutState.CONSUMED}
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)
    _no_price(capsys.readouterr().out)


def test_a_judgment_of_another_symbol_consumes_nothing(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _ = _sealed_repo(sealed_base, tmp_path)
    _retroactive_start(repo, "eurusd-audit", "EURUSD")
    _git(repo, "commit", "--quiet", "-am", "start row")
    _git(repo, "push", "--quiet", "origin", "main")
    capsys.readouterr()
    assert _judge(repo, "eurusd-audit") == 0
    printed = capsys.readouterr().out
    assert "違反の範囲に重なる封印の partition: 0（snapshot 0）" in printed
    assert not (_final(repo) / "access_log.jsonl").exists()
    changed = _git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert changed == ["research/quality_access_log.jsonl"]


def test_before_any_sealed_snapshot_only_the_judgment_row_is_committed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S5a の前（封印の partition が 0 件）: 判定の行だけを commit・push する。"""
    repo = _repo(tmp_path)
    _retroactive_start(repo, "early", "USDJPY")
    origin = _publish_repo(repo, tmp_path)
    capsys.readouterr()
    assert _judge(repo, "early") == 0
    printed = capsys.readouterr().out
    assert "違反の範囲に重なる封印の partition: 0（snapshot 0）" in printed
    assert "消費の記録: この回に 0 / 0 件追記した" in printed
    assert isinstance(_rows(repo).rows[-1], QualityAccessJudgment)
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)
    changed = _git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert changed == ["research/quality_access_log.jsonl"]


def test_a_legacy_holdout_partition_is_consumed_only_while_it_is_sealed(tmp_path: Path) -> None:
    """旧データの snapshot の `LEGACY_HOLDOUT` も封印の区分（ADR-0035 第0項の 3）。"""
    repo = _repo(tmp_path)
    _retroactive_start(repo, "legacy", "USDJPY")
    snapshots = repo / "data" / "snapshots"
    store = ParquetSnapshotStore(root=snapshots)
    hourly = market.series()
    record = synthetic.partition(hourly, AccessClass.LEGACY_HOLDOUT)
    unseen = synthetic.manifest(
        partitions=(record,),
        legacy_access=(
            LegacyAccessRecord(
                series_id=hourly,
                interval=Interval(start=record.interval.start, end=record.interval.end),
                observation=LegacyObservation.NOT_OBSERVED,
            ),
        ),
    )
    store.write_manifest(str(unseen.snapshot_id()), unseen)
    found = snapshot_sealed_partitions(snapshots, legacy=True)
    assert [(item.snapshot_id, item.partition.state) for item in found] == [
        (str(unseen.snapshot_id()), HoldoutState.SEALED)
    ]
    assert snapshot_sealed_partitions(snapshots) == []  # 受入れの例外 2 は旧データを数えない
    origin = _publish_repo(repo, tmp_path)
    assert _judge(repo, "legacy") == 0
    (after,) = snapshot_sealed_partitions(snapshots, legacy=True)
    assert after.partition.state is HoldoutState.CONSUMED
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)


# --- 止まる場合（何も書かない）---------------------------------------------------------------


def test_an_existing_lock_stops_before_anything_is_written(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    (repo / "research" / "quality_access_log.lock").write_text("held\n")
    before, head = _snapshot_bytes(repo), _git(repo, "rev-parse", "HEAD")
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    assert "失敗（lock）" in printed and "判定の行: 追記していない" in printed
    assert _snapshot_bytes(repo) == before
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)


def test_an_origin_ahead_of_the_working_tree_stops_before_anything_is_written(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """origin に知らない追記があれば止める（ADR-0014 の消費の手順 (1)）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "--quiet", str(origin), str(other)], check=True)
    _git(other, "config", "user.name", "o")
    _git(other, "config", "user.email", "o@example.invalid")
    (other / "note.txt").write_text("x\n")
    _git(other, "add", "note.txt")
    _git(other, "commit", "--quiet", "-m", "other")
    _git(other, "push", "--quiet", "origin", "main")
    before = _snapshot_bytes(repo)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    assert "失敗（base）" in capsys.readouterr().out
    assert _snapshot_bytes(repo) == before


def test_an_unknown_access_or_an_unreadable_consumption_log_stops(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _ = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    before = _snapshot_bytes(repo)
    assert _judge(repo, "no-such-access") == 1
    assert "失敗（read）" in capsys.readouterr().out
    (_final(repo) / "access_log.jsonl").write_text("{broken\n")
    before = _snapshot_bytes(repo)
    assert _judge(repo, accept_id) == 1
    assert "失敗（state）" in capsys.readouterr().out
    assert _snapshot_bytes(repo) == before


def test_a_pending_sealed_snapshot_in_the_range_stops(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """暫定 snapshot の `SEALED` の partition が範囲に重なれば止める（仮置き）。"""
    repo, _ = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    copy = next((repo / "docs" / "data" / "sealed").iterdir()) / "manifest.json"
    assert _accept(repo, copy, variant="candidate") == 0
    before = _snapshot_bytes(repo)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    assert "失敗（pending）" in printed and STOPPED_COUNTS in printed
    assert _snapshot_bytes(repo) == before


@pytest.mark.parametrize("name", ["_other", "failed"])
def test_any_other_unreadable_pending_directory_still_stops(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """別に見るのは `_failed/` だけ。ほかの読めないディレクトリは「確かめられない」で止める。"""
    repo, _ = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    (repo / "data" / "snapshots" / "_pending" / name).mkdir(parents=True)
    before = _snapshot_bytes(repo)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    assert "失敗（state）" in printed and f"the pending snapshot {name} cannot be read" in printed
    assert _snapshot_bytes(repo) == before


# --- よけておいた取り込み（`_pending/_failed/`。ADR-0035 の 2026-12-27 の追補）--------------------


def _put_aside(
    repo: Path,
    name: str,
    series: SeriesId,
    week: UtcTime = synthetic.SEALED_WEEK,
    state: HoldoutState = HoldoutState.SEALED,
) -> Path:
    """よけておいた取り込み（人工。封印の partition 1 つの一覧だけ）を `_failed/<name>/` に置く。"""
    record = synthetic.partition(series, AccessClass.FORWARD_HOLDOUT)
    partition_id = replace(record.partition_id, period_start=week)
    manifest = synthetic.manifest(
        partitions=(replace(record, partition_id=partition_id),),
        series_records=(
            SeriesManifest(
                series_id=series,
                covered_interval=synthetic.COVERED,
                bar_count=record.bar_count,
                partitions=(partition_id,),
            ),
        ),
        sealed_initial_states=(
            SealedInitialState(
                partition_id=partition_id,
                state=state,
                reasons=() if state is HoldoutState.SEALED else ("VIOLATION_JUDGMENT",),
            ),
        ),
    )
    snapshots = repo / "data" / "snapshots"
    ParquetSnapshotStore(root=snapshots).write_manifest(f"_pending/_failed/{name}", manifest)
    return snapshots / "_pending" / "_failed" / name


def test_a_set_aside_snapshot_in_the_range_stops_until_it_is_moved_out(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """人間が `_failed/<暫定の識別子>.<n>/`（ADR-0036 第7項）へよけた物も、範囲に重なれば止める。

    乾式実行も本番も、何も書かずに止まる。止まった文は、どれがよけた物かと、次にすること（消さずに
    置き場の外へ移す）を言う。そのとおり移せば、続きから動く。
    """
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    copy = next((repo / "docs" / "data" / "sealed").iterdir()) / "manifest.json"
    assert _accept(repo, copy, variant="candidate") == 0
    (directory,) = _pending(repo)
    aside = directory.parent / "_failed" / f"{directory.name}.1"
    aside.parent.mkdir()
    directory.rename(aside)
    before, head = _snapshot_bytes(repo), _git(repo, "rev-parse", "HEAD")
    for extra in (("--dry-run",), ()):
        capsys.readouterr()
        assert _judge(repo, accept_id, *extra) == 1
        printed = capsys.readouterr().out
        assert "失敗（pending）" in printed and "判定の行: 追記していない" in printed
        assert f"{aside}（重なる SEALED の partition: 5）" in printed
        assert STOPPED_COUNTS in printed  # 上の行の件数と、画面の中で食い違わない
        assert f"消さずに {repo / 'data' / 'snapshots'} の外" in printed
        _no_price(printed)
        assert _snapshot_bytes(repo) == before
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)
    aside.rename(tmp_path / "examined")
    assert _judge(repo, accept_id) == 0
    assert "消費の記録: この回に 5 / 5 件追記した" in capsys.readouterr().out
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin) != head
    (tmp_path / "examined").rename(aside)  # よけた所へ戻せばまた止まり、使用済みの件数も出る
    assert _judge(repo, accept_id) == 1
    assert "partition: 5（snapshot 1）。うち既に使用済み: 5\n" in capsys.readouterr().out


@pytest.mark.parametrize("case", ["another symbol", "another week", "already consumed"])
def test_a_set_aside_snapshot_outside_the_range_does_not_stop(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    """よけた物の中身の一覧を見て、`SEALED` の partition が範囲に重ならなければ、止めずに進む。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    judged = existing_sealed_partitions(repo / "data" / "snapshots")[0].partition_id
    week = judged.period_start
    assert week is not None
    access_id = _access_ids(repo)[1]  # 分類の閲覧（対象は partition。同じ系列・重なる期間だけ）
    if case == "another symbol":
        aside = _put_aside(repo, "a.1", market.series(Symbol("EURUSD")), week)
    elif case == "another week":
        aside = _put_aside(repo, "a.1", judged.series, UtcTime(week.value + timedelta(days=7)))
    else:
        aside = _put_aside(repo, "a.1", judged.series, week, HoldoutState.CONSUMED)
    kept = (aside / "manifest.json").read_bytes()
    capsys.readouterr()
    assert _judge(repo, access_id, "--dry-run") == 0
    assert _judge(repo, access_id) == 0
    printed = capsys.readouterr().out
    assert "失敗" not in printed and "消費の記録: この回に 5 / 5 件追記した" in printed
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)
    assert (aside / "manifest.json").read_bytes() == kept  # よけた物には触らない


@pytest.mark.parametrize(
    "case", ["no manifest", "broken", "altered", "dangling link", "link to a file"]
)
def test_a_set_aside_snapshot_that_cannot_be_read_counts_as_overlapping(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    """一覧を読めない物は、重なるとみなして止める（読めれば重ならない、別の銘柄の違反で確かめる）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    _retroactive_start(repo, "eurusd-audit", "EURUSD")
    aside = _put_aside(repo, "a.1", market.series())  # USDJPY（一覧を読めれば重ならない）
    assert _judge(repo, "eurusd-audit", "--dry-run") == 0
    listing = aside / "manifest.json"
    if case == "broken":
        listing.write_text("{broken\n", encoding="utf-8")
    elif case == "altered":
        payload = json.loads(listing.read_text(encoding="utf-8"))
        payload["snapshot_id"] = "0" * 64
        listing.write_text(json.dumps(payload), encoding="utf-8")
    else:
        listing.unlink()  # 受入れは一覧を最後に書くので、途中で止まった取り込みには無い
        if case != "no manifest":  # リンクは、指す先がファイルでも、無くても見る
            target = tmp_path / "target"
            if case == "link to a file":
                target.write_bytes(b"\0")
            aside.rmdir()
            aside.symlink_to(target)
    before, head = _snapshot_bytes(repo), _git(repo, "rev-parse", "HEAD")
    for extra in (("--dry-run",), ()):
        capsys.readouterr()
        assert _judge(repo, "eurusd-audit", *extra) == 1
        printed = capsys.readouterr().out
        assert "失敗（pending）" in printed and "判定の行: 追記していない" in printed
        assert f"{aside}（中身の一覧 manifest.json を読めない" in printed
        assert "重なるとみなした" in printed and "消さずに" in printed
        assert _snapshot_bytes(repo) == before
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)


@pytest.mark.parametrize(
    ("case", "error"),
    [
        pytest.param("closed", "PermissionError", marks=NOT_ROOT),
        pytest.param("names only", "PermissionError", marks=NOT_ROOT),
        ("dangling link", "FileNotFoundError"),
        ("a file", "NotADirectoryError"),
    ],
)
def test_a_set_aside_folder_that_cannot_be_read_counts_as_overlapping(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str, error: str
) -> None:
    """よける置き場そのものを読めないときも、重なるとみなして止める（中に何があるか分からない）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    _retroactive_start(repo, "eurusd-audit", "EURUSD")
    folder = _put_aside(repo, "a.1", market.series()).parent  # USDJPY（読めれば重ならない）
    assert _judge(repo, "eurusd-audit", "--dry-run") == 0
    if error != "PermissionError":
        shutil.rmtree(folder)
        if case == "a file":
            folder.write_bytes(b"\0")
        else:
            folder.symlink_to(tmp_path / "nowhere")
    before, head = _snapshot_bytes(repo), _git(repo, "rev-parse", "HEAD")
    if error == "PermissionError":
        folder.chmod(0 if case == "closed" else 0o444)
    try:
        for extra in (("--dry-run",), ()):
            capsys.readouterr()
            assert _judge(repo, "eurusd-audit", *extra) == 1
            printed = capsys.readouterr().out
            assert "失敗（pending）" in printed and "判定の行: 追記していない" in printed
            assert f"  - {folder}（置き場を読めない（{error}）ので、重なるとみなした）\n" in printed
            assert "消さずに" in printed
    finally:
        if error == "PermissionError":
            folder.chmod(0o755)
    assert _snapshot_bytes(repo) == before
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)


def test_only_the_set_aside_snapshots_in_the_range_are_named(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """よけた物を 1 つずつ見て、重なる物と読めない物だけを文に並べる（重ならない物は出さない）。"""
    repo, _ = _sealed_repo(sealed_base, tmp_path)
    judged = existing_sealed_partitions(repo / "data" / "snapshots")[0].partition_id
    week = judged.period_start
    assert week is not None
    later = UtcTime(week.value + timedelta(days=7))
    overlapping = _put_aside(repo, "a.1", judged.series, week)
    outside = _put_aside(repo, "b.1", judged.series, later)
    unreadable = outside.parent / "c.2"
    unreadable.mkdir()
    before = _snapshot_bytes(repo)
    capsys.readouterr()
    assert _judge(repo, _access_ids(repo)[1]) == 1
    printed = capsys.readouterr().out
    assert f"  - {overlapping}（重なる SEALED の partition: 1）\n" in printed
    assert f"  - {unreadable}（中身の一覧" in printed
    assert str(outside) not in printed
    assert _snapshot_bytes(repo) == before


@pytest.mark.parametrize("name", [None, ".DS_Store"])
def test_a_set_aside_folder_without_snapshots_does_not_stop(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str | None
) -> None:
    """よけた物が無ければ止まらない（空の置き場も、macOS が作るふつうのファイルだけの置き場も）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    folder = repo / "data" / "snapshots" / "_pending" / "_failed"
    folder.mkdir(parents=True)
    if name is not None:
        (folder / name).write_bytes(b"\0")
    capsys.readouterr()
    assert _judge(repo, _access_ids(repo)[0]) == 0
    assert "消費の記録: この回に 5 / 5 件追記した" in capsys.readouterr().out
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)


# --- 途中で止まったとき（部分的な commit を残さない・やり直し）----------------------------------


def test_a_rejected_push_restores_the_appended_lines_and_a_retry_starts_over(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """push が断られたら commit を取り消し、追記も戻す（最終検証と同じ）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    head = _git(repo, "rev-parse", "HEAD")
    before = _snapshot_bytes(repo)
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    assert "失敗（push）" in printed and "commit: なし" in printed
    assert "restored to their content before this run" in printed
    assert "記録をこのコマンドを始める前の中身に戻した（origin には何も届いていない" in printed
    assert "やり直しは判定の行の追記から始め直す" in printed
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)  # commit は残らない
    assert _git(repo, "diff", "--cached", "--name-only") == ""
    assert _git(repo, "status", "--porcelain") == ""  # 追記は残らない
    assert _snapshot_bytes(repo) == before
    assert not [row for row in _rows(repo).rows if isinstance(row, QualityAccessJudgment)]
    hook.unlink()
    assert _judge(repo, accept_id) == 0
    printed = capsys.readouterr().out
    assert "判定の行: この回に追記した" in printed  # 判定の行の追記から始め直す
    assert "消費の記録: この回に 5 / 5 件追記した" in printed
    judgments = [row for row in _rows(repo).rows if isinstance(row, QualityAccessJudgment)]
    assert len(judgments) == 1
    lines = (_final(repo) / "access_log.jsonl").read_text().splitlines()
    assert len(lines) == 5
    assert {json.loads(line)["permit_id"] for line in lines} == {judgments[0].row_id}
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin) != head
    assert _git(repo, "status", "--porcelain") == ""


def test_a_rejected_push_keeps_the_lines_that_were_there_before_the_run(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """戻すのはこの回の追記だけ。前からあった未 commit の行（閲覧の開始の行）は残る。

    判定の対象の閲覧の開始の行がまだ commit されていないので、消えるとやり直せない（D09
    §9.10.13 の 2026-12-27 の注記）。
    """
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    _retroactive_start(repo, "usdjpy-audit", "USDJPY")
    assert "quality_access_log.jsonl" in _git(repo, "status", "--porcelain")  # 未 commit
    head = _git(repo, "rev-parse", "HEAD")
    before = _snapshot_bytes(repo)
    hook = _refuse(origin / "hooks" / "pre-receive")
    capsys.readouterr()
    assert _judge(repo, "usdjpy-audit") == 1
    printed = capsys.readouterr().out
    assert "失敗（push）" in printed and "commit: なし" in printed
    assert _snapshot_bytes(repo) == before
    assert "usdjpy-audit" in _access_ids(repo)
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)  # commit は残らない
    assert _git(repo, "diff", "--cached", "--name-only") == ""
    hook.unlink()
    assert _judge(repo, "usdjpy-audit") == 0  # 開始の行が残っているので、やり直せる
    printed = capsys.readouterr().out
    assert "判定の行: この回に追記した" in printed
    assert "消費の記録: この回に 5 / 5 件追記した" in printed
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin) != head
    assert _git(repo, "status", "--porcelain") == ""


def test_a_rejected_push_keeps_the_rows_of_an_earlier_run_that_was_not_committed(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """commit の前に止まった回の行は、やり直しの push が断られても残り、次のやり直しに入る。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    commits = _refuse(repo / ".git" / "hooks" / "pre-commit")
    assert _judge(repo, accept_id) == 1  # 判定の行と消費の記録が作業木に残る
    commits.unlink()
    before = _snapshot_bytes(repo)
    pushes = _refuse(origin / "hooks" / "pre-receive")
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    assert "失敗（push）" in printed
    assert "前からあった行は、commit していない物も残っている" in printed
    assert "前の回の判定の行が残っているので、やり直しはその続きから始める" in printed
    assert "判定の行の追記から始め直す" not in printed
    assert _snapshot_bytes(repo) == before
    pushes.unlink()
    assert _judge(repo, accept_id) == 0
    assert "既にあったので追記しなかった（やり直し）" in capsys.readouterr().out
    judgments = [row for row in _rows(repo).rows if isinstance(row, QualityAccessJudgment)]
    lines = (_final(repo) / "access_log.jsonl").read_text().splitlines()
    assert len(judgments) == 1 and len(lines) == 5
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize(
    "case",
    ["index lock", "ref lock", pytest.param("read-only folder", marks=NOT_ROOT), "HEAD moved"],
)
def test_a_rejected_push_that_is_not_fully_undone_is_not_reported_as_restored(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    """取り消しが最後まで終わらなければ、「戻した」と言わずに、残っていることがあると伝える。

    push が断られる直前に、手元の取り消しを妨げる出来事を起こす: git の 2 種類のロックが残る・
    消費の記録の置き場に書けない・別の commit が上に積まれる。
    """
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    head = _git(repo, "rev-parse", "HEAD")
    before = _snapshot_bytes(repo)
    final = _final(repo)
    another = (  # hook の中の git は origin を指しているので、その向きを外してから手元で打つ
        "unset $(git rev-parse --local-env-vars) GIT_QUARANTINE_PATH\n"
        f"git -C '{repo}' commit --quiet --allow-empty -m another"
    )
    happened = {
        "index lock": f": > '{repo}/.git/index.lock'",
        "ref lock": f": > '{repo}/.git/refs/heads/main.lock'",
        "read-only folder": f"chmod 555 '{final}'",
        "HEAD moved": another,
    }
    _refuse(origin / "hooks" / "pre-receive", happened[case])
    capsys.readouterr()
    try:
        assert _judge(repo, accept_id) == 1
    finally:
        final.chmod(0o755)
    printed = capsys.readouterr().out
    assert _origin_head(origin) == head
    after = (_git(repo, "rev-parse", "HEAD"), _snapshot_bytes(repo))
    assert after != (head, before)  # 始める前の状態に戻っていない
    stage = "restore" if case == "read-only folder" else "push"
    assert f"失敗（{stage}）" in printed
    assert "始める前の中身に戻した" not in printed and "commit: なし" not in printed
    assert "commit: 分からない（取り消しが最後まで終わらなかった）" in printed
    assert "手元に残っていることがある（origin には何も届いていない）" in printed
    assert "`git status` と `git log` で残った物を確かめてから、やり直す" in printed
    assert "the local commit was undone" not in printed
    _no_price(printed)


@pytest.mark.parametrize("case", ["index lock", pytest.param("read-only folder", marks=NOT_ROOT)])
def test_a_retry_after_an_unfinished_undo_publishes_the_rows_that_were_left(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    """止まった原因を除いてやり直せば、残った行の続きになる（画面の案内のとおり）。

    書き戻しの途中で止まっても、公開される消費の記録は、同じ記録にある判定の行を指す。
    """
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    head = _git(repo, "rev-parse", "HEAD")
    final = _final(repo)
    lock = repo / ".git" / "index.lock"
    blocked = f": > '{lock}'" if case == "index lock" else f"chmod 555 '{final}'"
    hook = _refuse(origin / "hooks" / "pre-receive", blocked)
    try:
        assert _judge(repo, accept_id) == 1
    finally:
        final.chmod(0o755)
    assert _git(repo, "rev-parse", "HEAD") == head  # commit は取り消され、足した行だけが残った
    assert len((final / "access_log.jsonl").read_text().splitlines()) == 5
    lock.unlink(missing_ok=True)
    hook.unlink()
    capsys.readouterr()
    assert _judge(repo, accept_id) == 0
    assert "既にあったので追記しなかった（やり直し）" in capsys.readouterr().out
    judgments = [row for row in _rows(repo).rows if isinstance(row, QualityAccessJudgment)]
    lines = (final / "access_log.jsonl").read_text().splitlines()
    assert {json.loads(line)["permit_id"] for line in lines} == {judgments[0].row_id}
    assert len(judgments) == 1 and len(lines) == 5
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin) != head
    assert _git(repo, "status", "--porcelain") == ""


def _cut_push(monkeypatch: pytest.MonkeyPatch, *, reach: bool, ask: bool) -> None:
    """push の応答が途切れる（人工）。`reach` なら origin に届き、`ask` でなければ尋ね直せない。"""
    original = GitHoldoutAccessLog._push

    def cut(self: GitHoldoutAccessLog, branch: str) -> None:
        if reach:
            original(self, branch)
        raise HoldoutAccessLogStop("push", "the response was cut (synthetic)")

    monkeypatch.setattr(GitHoldoutAccessLog, "_push", cut)
    if not ask:
        monkeypatch.setattr(GitHoldoutAccessLog, "has_commit_at_origin", lambda self, commit: None)


def test_a_cut_push_response_that_reached_origin_is_a_success(
    sealed_base: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """push の結果が分からなければ origin に尋ね直し、届いていれば成功（終了コード 0）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    head = _git(repo, "rev-parse", "HEAD")
    _cut_push(monkeypatch, reach=True, ask=True)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 0
    printed = capsys.readouterr().out
    assert "（origin の既定ブランチへ push した）" in printed
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin) != head
    assert _git(repo, "status", "--porcelain") == ""
    assert len((_final(repo) / "access_log.jsonl").read_text().splitlines()) == 5


def test_a_cut_push_response_that_did_not_reach_origin_is_a_rejection(
    sealed_base: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """尋ね直して届いていなければ、断られたときと同じく commit を取り消し、追記を戻す。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    head = _git(repo, "rev-parse", "HEAD")
    before = _snapshot_bytes(repo)
    _cut_push(monkeypatch, reach=False, ask=True)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    assert "失敗（push）" in printed and "commit: なし" in printed
    assert "このコマンドを始める前の中身に戻した" in printed
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)
    assert _git(repo, "status", "--porcelain") == ""
    assert _snapshot_bytes(repo) == before


def test_a_cut_push_response_that_cannot_be_checked_keeps_the_local_commit(
    sealed_base: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """origin に尋ね直せなければ、commit と追記を手元に残して止める（終了コード 1）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    head = _git(repo, "rev-parse", "HEAD")
    _cut_push(monkeypatch, reach=False, ask=False)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    local = _git(repo, "rev-parse", "HEAD")
    assert local != head == _origin_head(origin)  # commit は手元に残り、origin には無い
    assert "失敗（push）" in printed and "cannot be asked" in printed
    assert "lock" not in printed  # 違反判定コマンドは公開の時点でロックを持たない
    assert f"commit: {local}（push の結果が分からない。手元に残した" in printed
    assert "始める前の中身に戻した" not in printed
    assert _git(repo, "status", "--porcelain") == ""  # 追記は手元の commit に入っている
    assert len((_final(repo) / "access_log.jsonl").read_text().splitlines()) == 5
    _no_price(printed)


def test_a_failed_consumption_append_leaves_no_commit_and_a_retry_adds_only_the_rest(
    sealed_base: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    head = _git(repo, "rev-parse", "HEAD")
    original = GitHoldoutAccessLog.append_row
    calls = {"n": 0}

    def flaky(self: GitHoldoutAccessLog, *args: object, **kwargs: object) -> str:
        calls["n"] += 1
        if calls["n"] == 3:
            raise HoldoutAccessLogStop("append", "synthetic failure")
        return original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(GitHoldoutAccessLog, "append_row", flaky)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    assert "失敗（append）" in printed and "この回に 2 / 5 件追記した" in printed
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)
    monkeypatch.setattr(GitHoldoutAccessLog, "append_row", original)
    retry = [
        "gate",
        "judge-violation",
        "--access-id",
        accept_id,
        "--conditions",
        "6",
        "--by",
        "別の人",
        "--judged-at",
        JUDGED_AT,
        "--repo-root",
        str(repo),
    ]
    assert main(retry) == 0
    printed = capsys.readouterr().out
    assert "この回に 3 / 3 件追記した" in printed
    assert "入力が違う項目（既にある行を使った）: violated_conditions, judged_by" in printed
    lines = (_final(repo) / "access_log.jsonl").read_text().splitlines()
    assert len(lines) == 5 and len({json.loads(line)["partition"] for line in lines}) == 5
    assert {json.loads(line)["actor"] for line in lines} == {"人間"}  # 既にある判定の行の判定者
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin) != head


def test_an_edited_record_file_is_never_committed(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """作業木の記録が「commit 済みの内容 + 追記」でなければ止める（追記専用）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    log = repo / "research" / "quality_access_log.jsonl"
    accept_rows, finalize_rows = (
        log.read_bytes().splitlines(keepends=True)[:2],
        log.read_bytes().splitlines(keepends=True)[2:],
    )
    log.write_bytes(
        b"".join(finalize_rows + accept_rows)
    )  # 2 つの閲覧の順を入れ替えた（構造は正しい）
    before = _snapshot_bytes(repo)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    assert "失敗（base）" in capsys.readouterr().out
    assert _snapshot_bytes(repo) == before
    head = _git(repo, "rev-parse", "HEAD")
    assert head == _origin_head(origin)


def test_the_git_log_satisfies_the_port() -> None:
    assert issubclass(GitHoldoutAccessLog, HoldoutAccessLog)


def test_a_consumption_log_that_git_ignores_stops_before_anything_is_written(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """origin に届かない（版管理されない）消費の記録には書かない（ADR-0014）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    # 消費の記録はまだ無い（最初の消費）。無い置き場にも無視の規則を当てる（Codex 2 巡目）。
    assert not (_final(repo) / "access_log.jsonl").exists()
    with (repo / ".gitignore").open("a", encoding="utf-8") as handle:
        handle.write("data/snapshots/*/access_log.jsonl\n")
    _git(repo, "commit", "--quiet", "-am", "ignore the consumption logs")
    _git(repo, "push", "--quiet", "origin", "main")
    before = _snapshot_bytes(repo)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    assert "失敗（base）" in capsys.readouterr().out
    assert _snapshot_bytes(repo) == before
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)


def test_a_committed_consumption_log_missing_from_the_working_tree_stops(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """消えた記録を空の履歴と読んで、新しいファイルで履歴を置き換えない（Codex 1 巡目）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    log = _final(repo) / "access_log.jsonl"
    partition = existing_sealed_partitions(repo / "data" / "snapshots")[0].partition_id
    line = {
        "actor": "t",
        "kind": "CONSUMED",
        "partition": str(partition),
        "purpose": "",
        "recorded_at": "2026-11-15T00:00:00Z",
    }
    log.write_text(json.dumps(line, sort_keys=True) + "\n")
    _git(repo, "add", str(log))
    _git(repo, "commit", "--quiet", "-m", "one consumption")
    _git(repo, "push", "--quiet", "origin", "main")
    log.unlink()
    before = _snapshot_bytes(repo)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    printed = capsys.readouterr().out
    assert "失敗（base）" in printed and "missing from the working tree" in printed
    assert _snapshot_bytes(repo) == before and not log.exists()
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)


def test_a_refused_commit_leaves_nothing_staged(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """commit が断られたら（hook など）commit は無く、この回に index へ置いたファイルも外す。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    head = _git(repo, "rev-parse", "HEAD")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    capsys.readouterr()
    assert _judge(repo, accept_id) == 1
    assert "失敗（commit）" in capsys.readouterr().out
    assert _git(repo, "rev-parse", "HEAD") == head == _origin_head(origin)
    assert _git(repo, "diff", "--cached", "--name-only") == ""
    hook.unlink()
    assert _judge(repo, accept_id) == 0
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin) != head


def test_another_judgment_with_sealed_partitions_left_stops_first(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """他の閲覧の判定の範囲に SEALED が残れば、その閲覧のやり直しを先にする（Codex 3 巡目）。"""
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    judged = QualityAccessJudgment(
        row_id="a-judgment",
        access_id=accept_id,
        violated_conditions=frozenset({1}),
        judged_at=UtcTime.parse(JUDGED_AT),
        judged_by="人間",
    )
    assert QualityAccessLogFile(repo).append(judged) == judged  # 消費の記録の前に止まった跡
    _retroactive_start(repo, "eurusd-audit", "EURUSD")
    before = _snapshot_bytes(repo)
    capsys.readouterr()
    assert _judge(repo, "eurusd-audit") == 1
    printed = capsys.readouterr().out
    assert "失敗（other-judgment）" in printed and accept_id in printed
    assert _snapshot_bytes(repo) == before
    assert _judge(repo, accept_id) == 0  # 先にやり直すと
    assert _judge(repo, "eurusd-audit") == 0  # 次の判定へ進める
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)


def test_an_unpublished_consumption_of_another_judgment_is_committed_with_the_log(
    sealed_base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """前の判定の commit が断られて残った消費の記録は、次の判定の commit に一緒に入る。

    push が断られたときは追記を戻す（最終検証にそろえた）ので、残るのは commit の前に止まった回。
    """
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    accept_id = _access_ids(repo)[0]
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    assert _judge(repo, accept_id) == 1
    hook.unlink()
    _retroactive_start(repo, "eurusd-audit", "EURUSD")
    capsys.readouterr()
    assert _judge(repo, "eurusd-audit") == 0
    final = _final(repo)
    changed = _git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert f"data/snapshots/{final.name}/access_log.jsonl" in changed
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "rev-parse", "HEAD") == _origin_head(origin)
