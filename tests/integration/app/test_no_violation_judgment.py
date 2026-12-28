"""「違反でない」の行を足す管理コマンド（`odyssey-fx gate judge-no-violation`）。

ADR-0035 の追補 2026-12-27 と、D50 の軽い c の 5 つの動き: (1) 封印の状態が変わらない、(2) 今ある
行が前と同じに読める、(3) 「開始」の行が無い閲覧には書けない、(4) 決めた順番のほかは断る、(5) 書いた
行を読み直すと同じになる。

**人工のデータと一時ディレクトリだけ**を使う。版管理の閲覧の記録は読まない。識別子・日付・名前は
どれも架空。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from odyssey_fx.app.cli.main import main
from odyssey_fx.app.sealed_intake import snapshot_sealed_partitions
from odyssey_fx.app.swap_sealed import SWAP_SEALED_TOOL
from odyssey_fx.common.symbol import Symbol
from odyssey_fx.common.time import UtcTime
from odyssey_fx.marketdata.adapters.quality_access_log_store import (
    QUALITY_ACCESS_LOCK_PATH,
    QUALITY_ACCESS_LOG_PATH,
    quality_access_line_bytes,
)
from odyssey_fx.marketdata.domain.access import AccessClass, HoldoutState
from odyssey_fx.marketdata.domain.quality_access import (
    PRE_PERMIT_MECHANISM,
    RESEARCH_QUALITY_CLASSES,
    AccessPeriod,
    QualityAccessEnd,
    QualityAccessJudgment,
    QualityAccessNoViolation,
    QualityAccessResult,
    QualityAccessRow,
    QualityAccessStart,
    QualityCheckKind,
    QualityOutputKind,
    QualityRecordKind,
    RawFileTarget,
    ToolRef,
    completed_access_ids,
)
from tests.integration.app.test_violation_judgment import (
    _access_ids,
    _git,
    _isolated_git,  # noqa: F401 - 自動で効く準備（実際の git の設定と origin に触れない）
    _judge,
    _origin_head,
    _rows,
    _sealed_repo,
    _snapshot_bytes,
    sealed_base,  # noqa: F401 - 人工の封印の保存データ
)

pytestmark = pytest.mark.repo_inputs("docs/design/counting_rules/", "docs/design/time_rules/")

T = UtcTime.parse
JUDGED_AT = "2030-01-20T00:00:00Z"
#: 記録の中身が画面に出ないことを見る目印（人工）。
MARK = "MARK-NOT-FOR-SCREEN"
LOG = QUALITY_ACCESS_LOG_PATH.as_posix()

START = QualityAccessStart(
    row_id="a1-s",
    access_id="a1",
    accessed_at=T("2030-01-05T00:00:00Z"),
    tool=ToolRef(name="synthetic", version="1"),
    classes=frozenset({AccessClass.HOLDOUT_SINCE_2024}),
    period=AccessPeriod(start=T("2024-01-01T00:00:00Z"), end=None),
    output_kinds=frozenset({QualityOutputKind.COUNTS}),
    permit_id="permit-a1",
    targets=(RawFileTarget(location=f"data/raw/{MARK}", sha256="a" * 64, symbol=Symbol("USDJPY")),),
    check_kind=QualityCheckKind.ACCEPTANCE,
    record_kind=QualityRecordKind.LIVE,
)
END = QualityAccessEnd(
    row_id="a1-e",
    access_id="a1",
    finished_at=T("2030-01-05T00:10:00Z"),
    result=QualityAccessResult.COMPLETED,
    record_kind=QualityRecordKind.LIVE,
)
JUDGMENT = QualityAccessJudgment(
    row_id="a1-j",
    access_id="a1",
    violated_conditions=frozenset({1}),
    judged_at=T("2030-02-01T00:00:00Z"),
    judged_by="human",
)
CLEARED = QualityAccessNoViolation(
    row_id="a1-n", access_id="a1", judged_at=T(JUDGED_AT), judged_by="human"
)


def _log_repo(tmp_path: Path, *rows: QualityAccessRow) -> Path:
    repo = tmp_path / "repo"
    (repo / "research").mkdir(parents=True)
    (repo / LOG).write_bytes(b"".join(quality_access_line_bytes(row) for row in rows))
    return repo


def _clear(repo: Path, access_id: str = "a1", *extra: str, judged_at: str = JUDGED_AT) -> int:
    return main(
        ["gate", "judge-no-violation", "--access-id", access_id, "--by", "架空の判定者"]
        + ["--judged-at", judged_at, "--repo-root", str(repo), *extra]
    )


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_the_row_is_appended_to_the_given_log_only_and_read_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _log_repo(tmp_path, START, END)
    before = _tree(tmp_path)
    assert _clear(repo) == 0
    after = _tree(tmp_path)
    key = f"repo/{LOG}"
    assert {name for name in after if after[name] != before.get(name)} == {key}
    assert after.keys() == before.keys()  # ロックも残らない
    row = _rows(repo).rows[-1]
    assert isinstance(row, QualityAccessNoViolation)
    assert (row.access_id, str(row.judged_at), row.judged_by) == ("a1", JUDGED_AT, "架空の判定者")
    # 前からある行は 1 バイトも変わらず、足したのは 1 行だけ。
    assert after[key] == before[key] + quality_access_line_bytes(row)
    assert _rows(repo).rows[:2] == (START, END)
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "「違反でない」の行を 1 行足した（封印の状態は変わらない）",
        f"  行の識別子: {row.row_id}",
        "  閲覧の識別子: a1",
        f"  判定の日時: {JUDGED_AT}",
        "  判定者: 架空の判定者",
        "  次: 人間が commit と push をし、PR で main に入れる（まだどちらもしていない）",
    ]


def test_the_dry_run_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _log_repo(tmp_path, START, END)
    before = _tree(tmp_path)
    assert _clear(repo, "a1", "--dry-run") == 0
    assert _tree(tmp_path) == before
    assert capsys.readouterr().out.splitlines() == [
        "乾式実行: 何も書いていない。足せる行の中身は次のとおり",
        "  閲覧の識別子: a1",
        f"  判定の日時: {JUDGED_AT}",
        "  判定者: 架空の判定者",
    ]


STOPPED = replace(END, result=QualityAccessResult.STOPPED)
AUDIT = replace(START, record_kind=QualityRecordKind.RETROACTIVE, permit_id=PRE_PERMIT_MECHANISM)
RESEARCH = replace(
    START,
    classes=RESEARCH_QUALITY_CLASSES,
    check_kind=QualityCheckKind.RAW_FILE_VERIFICATION,
)


@pytest.mark.parametrize(
    "rows",
    [
        (START,),  # 「終了」の行が無い（強制終了など）
        (START, STOPPED),
        (replace(START, tool=SWAP_SEALED_TOOL), END),
        (replace(START, classes=frozenset({AccessClass.FORWARD_HOLDOUT})), END),
    ],
)
def test_any_sealed_intake_can_be_cleared_and_its_result_stays(
    tmp_path: Path, rows: tuple[QualityAccessRow, ...]
) -> None:
    repo = _log_repo(tmp_path, *rows)
    assert _clear(repo) == 0
    after = _rows(repo).rows
    assert after[:-1] == rows  # 「終了」の行は増えず、結果も変わらない
    assert isinstance(after[-1], QualityAccessNoViolation)
    assert completed_access_ids(after) == completed_access_ids(rows)


@pytest.mark.parametrize(
    ("rows", "reason", "code"),
    [
        ((), "「開始」の行が", None),
        ((replace(START, access_id="b1"),), "「開始」の行が", None),
        ((RESEARCH, END), "研究期間の原ファイルの確かめ", None),
        ((START, END, JUDGMENT), "違反の行がある", None),
        ((START, END, CLEARED), "既にある", None),
        ((START, END, CLEARED, JUDGMENT), "違反の行がある", None),
        (
            (AUDIT, replace(END, record_kind=QualityRecordKind.RETROACTIVE)),
            "後から記録した監査",
            None,
        ),
        (
            (replace(START, classes=frozenset({AccessClass.LEGACY_HOLDOUT})), END),
            "封印の取り込みの閲覧ではない",
            None,
        ),
        ((START, END, JUDGMENT, CLEARED), "違反の行がある", None),
        ((START, CLEARED, replace(CLEARED, row_id="n2")), "既にある", None),
        ((CLEARED, START), "並びに誤り", "NO_VIOLATION_WITHOUT_START"),
    ],
)
def test_a_refusal_writes_nothing_and_prints_only_fixed_text(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    rows: tuple[QualityAccessRow, ...],
    reason: str,
    code: str | None,
) -> None:
    repo = _log_repo(tmp_path, *rows)
    before = _tree(tmp_path)
    assert _clear(repo) == 1
    assert _tree(tmp_path) == before
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert lines[0] == "「違反でない」の行を足せなかった"
    assert reason in lines[1]
    assert lines[2:] == ([] if code is None else [f"  種類: {code}"])
    assert MARK not in captured.out + captured.err


def _broken_line(repo: Path) -> None:
    (repo / LOG).write_bytes(f'{{"{MARK}": 1}}\n'.encode())


def _held_lock(repo: Path) -> None:
    (repo / QUALITY_ACCESS_LOCK_PATH).write_text(MARK, encoding="utf-8")


def _linked_out(repo: Path) -> None:
    outside = repo.parent / "outside.jsonl"
    (repo / LOG).rename(outside)
    (repo / LOG).symlink_to(outside)


@pytest.mark.parametrize(
    ("spoil", "reason"),
    [
        (_broken_line, "読めないか"),
        (_held_lock, "ロックがある"),
        (_linked_out, "外を指している"),
        (lambda repo: (repo / LOG).unlink(), "読めないか"),
    ],
)
def test_an_unusable_log_is_left_as_it_is(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    spoil: Callable[[Path], None],
    reason: str,
) -> None:
    repo = _log_repo(tmp_path, START, END)
    spoil(repo)
    before = _tree(tmp_path)
    assert _clear(repo) == 1
    assert _tree(tmp_path) == before
    captured = capsys.readouterr()
    assert reason in captured.out
    assert MARK not in captured.out + captured.err


def test_a_wrong_argument_is_not_echoed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _log_repo(tmp_path, START, END)
    assert _clear(repo, judged_at=MARK) == 1
    captured = capsys.readouterr()
    assert "引数の形が合わない" in captured.out
    assert MARK not in captured.out + captured.err


def test_the_sealed_state_stays_and_a_later_violation_still_consumes_it(
    sealed_base: Path,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, origin = _sealed_repo(sealed_base, tmp_path)
    access = _access_ids(repo)[0]
    snapshots = repo / "data" / "snapshots"

    def states() -> set[HoldoutState | None]:
        return {item.partition.state for item in snapshot_sealed_partitions(snapshots)}

    before, head = _snapshot_bytes(repo), _git(repo, "rev-parse", "HEAD")
    published = _origin_head(origin)
    assert states() == {HoldoutState.SEALED}
    assert _clear(repo, access) == 0
    after = _snapshot_bytes(repo)
    assert {name for name in after if after[name] != before.get(name)} == {LOG}
    assert states() == {HoldoutState.SEALED}
    # commit も push もしない。
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _origin_head(origin) == published

    # 「違反でない」の行を PR で main に入れた後（ここでは人工の origin に入れる）、違反と分かった。
    _git(repo, "commit", "--quiet", "-am", "record")
    _git(repo, "push", "--quiet", "origin", "main")
    assert _judge(repo, access) == 0
    kinds = [type(row) for row in _rows(repo).rows if row.access_id == access]
    assert kinds[-2:] == [QualityAccessNoViolation, QualityAccessJudgment]
    assert HoldoutState.CONSUMED in states()
    capsys.readouterr()

    # 違反の後に「違反でない」で打ち消すことはできない。
    judged = _snapshot_bytes(repo)
    assert _clear(repo, access) == 1
    assert _snapshot_bytes(repo) == judged
    assert "違反の行がある" in capsys.readouterr().out
