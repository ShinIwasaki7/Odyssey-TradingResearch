"""検査 1: 3 つの台帳の読込の検査と、台帳と封印の記録が追記だけであること（D25 §6.3 の 1。関門
AU3 の「壊した台帳・途中を書き換えた台帳で CI が落ちる試験」）。人工の台帳と記録で確かめ、本物の
台帳と記録は合否だけを見る。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.fixtures.runner_ci import (
    CONSUMPTION_LOG,
    FINAL,
    QUALITY_LOG,
    REVIEW,
    TRIAL,
    ledgers,
    log_rows,
    make_input,
    trial_ledger,
)
from tools.ops.runner_ci.ledgers import LEDGERS, check_ledgers
from tools.ops.runner_ci.model import CheckInput, CheckResult, GitSnapshot, Status

pytestmark = pytest.mark.repo_inputs(
    "research/adoption_reviews.jsonl",
    "research/final_validations.jsonl",
    "research/quality_access_log.jsonl",
    "research/trial_ledger.jsonl",
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _corrupt(data: bytes) -> bytes:
    """最初の行の中の 1 文字を変える（JSON のまま、ダイジェストが合わなくなる）。"""
    index = data.index(b'"execution":') if b'"execution":' in data else data.index(b'"prev":') - 3
    return data[:index] + data[index:].replace(b"1", b"2", 1)


def test_the_real_ledgers_pass_the_checks() -> None:
    files = {path: (REPO_ROOT / path).read_bytes() for _, path, _ in LEDGERS}
    checked = check_ledgers(make_input(files, files))
    assert checked.status is Status.PASS


def test_appending_lines_to_every_ledger_passes(tmp_path: Path) -> None:
    base = ledgers(tmp_path / "base", trial=2, review=1, final=1)
    head = ledgers(tmp_path / "head", trial=4, review=2, final=2)
    assert all(head[path].startswith(base[path]) for path in base)
    assert check_ledgers(make_input(base, head)).status is Status.PASS


@pytest.mark.parametrize("path", [TRIAL, REVIEW, FINAL])
def test_a_broken_line_fails(tmp_path: Path, path: str) -> None:
    base = ledgers(tmp_path)
    head = dict(base)
    lines = head[path].splitlines(keepends=True)
    broken = lines[0][:10] + b"x" + lines[0][11:]
    head[path] = broken + b"".join(lines[1:])
    checked = check_ledgers(make_input(base, head))
    assert checked.status is Status.FAIL
    assert any(path in message and "読込の検査" in message for message in checked.messages)


def test_a_changed_digest_in_the_trial_ledger_is_named_by_kind_and_line(tmp_path: Path) -> None:
    base = ledgers(tmp_path)
    head = dict(base, **{TRIAL: _corrupt(base[TRIAL])})
    checked = check_ledgers(make_input(head, head))
    assert checked.status is Status.FAIL
    assert any("LINE_CORRUPT（行 1）" in message for message in checked.messages)


def test_a_ledger_rewritten_in_the_middle_fails_the_append_only_check(tmp_path: Path) -> None:
    base = ledgers(tmp_path)
    # 鎖の整合した別の台帳（同じ行の数・読込の検査は通る）に置き換える = 途中の書き換え。
    rewritten = trial_ledger(2, name="b")
    head = dict(base, **{TRIAL: rewritten})
    checked = check_ledgers(make_input(base, head))
    assert checked.status is Status.FAIL
    assert any("追記だけでない" in message and "行 1" in message for message in checked.messages)


def test_removing_the_last_line_fails(tmp_path: Path) -> None:
    base = ledgers(tmp_path, trial=4)
    lines = base[TRIAL].splitlines(keepends=True)
    head = dict(base, **{TRIAL: b"".join(lines[:-1])})
    checked = check_ledgers(make_input(base, head))
    assert checked.status is Status.FAIL


def test_a_torn_tail_fails_in_ci(tmp_path: Path) -> None:
    base = ledgers(tmp_path)
    head = dict(base, **{TRIAL: base[TRIAL] + b'{"digest":'})
    checked = check_ledgers(make_input(base, head))
    assert checked.status is Status.FAIL
    assert any("TORN_TAIL" in message for message in checked.messages)


def test_a_missing_ledger_fails(tmp_path: Path) -> None:
    base = ledgers(tmp_path)
    head = {path: data for path, data in base.items() if path != REVIEW}
    checked = check_ledgers(make_input(base, head))
    assert checked.status is Status.FAIL
    assert any("FILE_MISSING" in message for message in checked.messages)


def test_a_new_ledger_may_only_start_empty(tmp_path: Path) -> None:
    head = ledgers(tmp_path)
    base = {path: data for path, data in head.items() if path != FINAL}
    assert check_ledgers(make_input(base, head)).status is Status.FAIL
    assert check_ledgers(make_input(base, dict(head, **{FINAL: b""}))).status is Status.PASS


def test_without_a_base_only_the_read_checks_apply(tmp_path: Path) -> None:
    head = ledgers(tmp_path)
    checked = check_ledgers(make_input(None, head))
    assert checked.status is Status.PASS
    assert any("基点が無い" in message for message in checked.messages)


def test_messages_do_not_carry_ledger_contents(tmp_path: Path) -> None:
    base = ledgers(tmp_path)
    head = dict(base, **{REVIEW: base[REVIEW].replace(b"DEFERRED", b"PROCEED", 1)})
    checked = check_ledgers(make_input(base, head))
    assert checked.status is Status.FAIL
    assert not any("DEFERRED" in message or "PROCEED" in message for message in checked.messages)


# --- 封印したデータの記録（D25 §6.3 の【2026-12-27 注記】）-------------------------------------

both_logs = pytest.mark.parametrize("path", [CONSUMPTION_LOG, QUALITY_LOG])


def _check_logs(tmp_path: Path, base: dict[str, bytes], head: dict[str, bytes]) -> CheckResult:
    """台帳は変えずに、記録だけを `base` から `head` に変えた入力を確かめる。"""
    same = ledgers(tmp_path)
    return check_ledgers(make_input(same | base, same | head))


@both_logs
def test_appending_to_a_sealed_log_or_adding_a_new_one_passes(tmp_path: Path, path: str) -> None:
    before = {path: log_rows(2)}
    assert _check_logs(tmp_path, before, {path: log_rows(3)}).status is Status.PASS
    assert _check_logs(tmp_path, before, before).status is Status.PASS
    assert _check_logs(tmp_path, {}, before).status is Status.PASS


@both_logs
@pytest.mark.parametrize(
    ("changed", "place"),
    [
        pytest.param(None, "消えている", id="deleted-file"),
        pytest.param(log_rows(2), "行 3", id="deleted-last-line"),
        pytest.param(b"", "行 1", id="emptied-file"),
        pytest.param(log_rows(3).replace(b"row-2", b"row-9"), "行 2", id="rewritten-line"),
        pytest.param(log_rows(4).replace(log_rows(1), b"", 1), "行 1", id="deleted-first-line"),
    ],
)
def test_a_sealed_log_may_only_grow(
    tmp_path: Path, path: str, changed: bytes | None, place: str
) -> None:
    checked = _check_logs(tmp_path, {path: log_rows(3)}, {} if changed is None else {path: changed})
    assert checked.status is Status.FAIL
    (problem,) = [message for message in checked.messages if path in message]
    assert place in problem
    # 出力はパスと行番号だけで、行の中身を出さない。
    assert "row-" not in "".join(checked.messages)


@both_logs
@pytest.mark.parametrize("rows", [pytest.param(1, id="append"), pytest.param(0, id="new-file")])
def test_a_torn_tail_in_a_sealed_log_fails(tmp_path: Path, path: str, rows: int) -> None:
    """書きかけを入れると、断片を切り詰めてから書く次の正しい追記が「追記だけ」に当たって落ちる。"""
    torn = log_rows(rows) + log_rows(1)[:-1]
    checked = _check_logs(tmp_path, {path: log_rows(rows)} if rows else {}, {path: torn})
    assert checked.status is Status.FAIL
    (problem,) = [message for message in checked.messages if path in message]
    assert "TORN_TAIL" in problem
    assert "row-" not in "".join(checked.messages)
    # 変わっていない記録の末尾は見ない（関係の無い PR まで落とさない）。
    assert _check_logs(tmp_path, {path: torn}, {path: torn}).status is Status.PASS


def test_the_real_sealed_logs_pass_the_checks() -> None:
    """本物の封印の記録を何も変えなければ通ること（合否だけを見る）。

    基点と先頭を同じにして、末尾の書きかけはここでは見ない。main に書きかけが残っているときに、
    関係の無い PR までこのテストで落とさないためである（書きかけは、それを足す変更で検査が落とす）。
    落ちたときの表示に中身が出ないように、中身をテストの変数に持たない。出るのはパスと種類だけ。
    """
    head = GitSnapshot(REPO_ROOT, "HEAD")
    assert head.list(QUALITY_LOG) == (QUALITY_LOG,)
    given = CheckInput(base=head, head=head, changes=(), pull_request=None)
    assert check_ledgers(given).status is Status.PASS


def test_the_log_of_every_snapshot_is_checked(tmp_path: Path) -> None:
    other = CONSUMPTION_LOG.replace("s-artificial", "s-other")
    base = {CONSUMPTION_LOG: log_rows(1), other: log_rows(1)}
    checked = _check_logs(tmp_path, base, {CONSUMPTION_LOG: log_rows(1)})
    assert checked.status is Status.FAIL
    assert [message for message in checked.messages if CONSUMPTION_LOG in message] == []
    assert len([message for message in checked.messages if other in message]) == 1
