"""D09 v0.3 の試行台帳の運用規則の意味論の行（D08 §7.4 の #18〜#29 の台帳の部分）。

1行1テストで名前を付けて固定する（D01 §9、D08 §2.1）。台帳はテストの中のリポジトリの
ルートディレクトリに作り、ロック・途中停止・合流は、ファイルを直接組み立てるか、追記の操作の途中で例外を起こす偽の書き込みで
作る（実データも git も使わない。D09 §13）。

- #18（`test_18_*`）: 書きかけの末尾（D09 §10.12.1 の W3・§10.12.2 の L0〜L2）。
- #19（`test_19_*`）: 行の鎖と合流（§10.12.5・L3）。
- #20（`test_20_*`）: 読込の検査の種類（L4〜L10。§10.12.2）。
- #21（`test_21_*`）: 採番とロックと末尾の照合（§10.12.1・§10.12.3 の1）。
- #23 の台帳の部分（`test_23_*`）: 途中停止の位置 a・b・c の台帳の状態（§10.12.4）。
- #24 の台帳の部分（`test_24_*`）: 結末の行は開始の行の項目を写す。不変項目が違えば L9。
- #27〜#29 の照合の部分（`test_27_*`〜`test_29_*`）: 成果物からの逆照合 L11 と数え直し待ち
  （§10.12.2。Q38・Q39）。実行の経路での振る舞いは `tests/integration/app/test_search_run.py`。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.common.canonical import digest, encode
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.common.time import Interval
from odyssey_fx.evaluation.adapters import fs_store
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_LOCK_PATH,
    append_trial_ledger_file,
    ledger_line_bytes,
    read_ledger_binding_records,
    read_trial_ledger_file,
)
from odyssey_fx.evaluation.application.ports import (
    TrialLedgerAppendRefused,
    TrialLedgerContents,
    TrialLedgerReadFailure,
    TrialLedgerRefusal,
)
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.search import (
    ComparisonBasis,
    ComparisonBasisV6,
    LedgerResults,
    LedgerRowKind,
    LineageSource,
    ParameterAxis,
    ScreeningLedgerResult,
    SearchPlan,
    SearchPlanKind,
    SearchVerdict,
    StageLedgerResult,
    StandardPurpose,
    TrialLedgerBinding,
    TrialLedgerDefect,
    TrialLedgerEntry,
    TrialLedgerEntryV3,
    TrialLedgerEntryV4,
    TrialLedgerEntryV5,
    TrialLedgerEntryV6,
    TrialLedgerEvent,
    TrialLedgerLine,
    count_prior_executions,
    finished_screening_entry,
    finished_stage_entry,
    last_digest,
    ledger_kind,
    ledger_kind_of_names,
    lineage_of,
    next_execution,
    screening_ledger_experiment_id,
    screening_result_of,
    stage_ledger_experiment_id,
    stage_result_of,
    unmatched_binding,
)
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from odyssey_fx.strategy.declarations.specs import IntValue
from tests.fixtures.evaluation.trial_ledger import (
    chain,
    experiment_id,
    finished,
    ledger_path,
    screening_started,
    stage_started,
    started,
    version_2,
    version_3,
    version_4,
    version_5,
    with_nonce,
    with_refs,
    without_candidate,
    write_ledger,
)
from tools.ops.runner_ci import ledgers


def _read(root: Path) -> TrialLedgerContents:
    contents = read_trial_ledger_file(ledger_path(root))
    assert isinstance(contents, TrialLedgerContents), contents
    return contents


def _failure(root: Path) -> TrialLedgerReadFailure:
    contents = read_trial_ledger_file(ledger_path(root))
    assert isinstance(contents, TrialLedgerReadFailure), contents
    return contents


# --- #18 書きかけの末尾 ------------------------------------------------------------


@pytest.mark.parametrize("fragment", [b'{"digest":"ab', b"not json at all", b"{}"])
def test_18_a_torn_tail_is_not_a_failure_and_the_next_append_trims_only_it(
    tmp_path: Path, fragment: bytes
) -> None:
    """改行で終わらない最後の断片は書きかけ: 完全な行だけと `torn_tail = true` を返す。次の追記は
    その断片だけを切り詰めてから足す（改行で終わる行は消えない）。"""
    lines = chain([started("a")])
    write_ledger(tmp_path, lines, tail=fragment)
    contents = _read(tmp_path)
    assert contents.lines == tuple(lines) and contents.torn_tail

    nxt = chain([started("b")], prev=lines[-1].digest)[0]
    assert append_trial_ledger_file(tmp_path, nxt) == nxt
    assert ledger_path(tmp_path).read_bytes() == ledger_line_bytes(lines[0]) + ledger_line_bytes(
        nxt
    )
    assert _read(tmp_path) == TrialLedgerContents(lines=(lines[0], nxt), torn_tail=False)


@pytest.mark.parametrize(
    "broken", [b"not json\n", b'{"digest":"x","entry":{},"prev":null}\n'], ids=["json", "digest"]
)
def test_18_a_broken_line_ending_with_a_newline_is_corrupt_even_when_last(
    tmp_path: Path, broken: bytes
) -> None:
    """改行で終わる行の壊れ（JSON でない・`digest` が合わない）は最後の行でも切り詰めず L2。"""
    write_ledger(tmp_path, [*chain([started("a")]), broken])
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.LINE_CORRUPT, 2)
    refused = append_trial_ledger_file(tmp_path, chain([started("b")])[0])
    assert isinstance(refused, TrialLedgerAppendRefused)
    assert refused.kind is TrialLedgerRefusal.READ_FAILED
    assert ledger_path(tmp_path).read_bytes().endswith(broken)


def test_18_a_line_written_in_full_counts_even_when_the_sync_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """行が完全に書けた後に同期が失敗すると追記は `WRITE_FAILED` を返すが、その行は次の読込で
    有効な行として数えられる（書き手の側は「書けたかどうか分からない」）。"""
    write_ledger(tmp_path, [])
    original = fs_store._append_bytes

    def write_then_fail(path: Path, keep: int, data: bytes) -> None:
        original(path, keep, data)
        raise OSError("fsync failed")

    monkeypatch.setattr(fs_store, "_append_bytes", write_then_fail)
    line = chain([started("a")])[0]
    refused = append_trial_ledger_file(tmp_path, line)
    assert isinstance(refused, TrialLedgerAppendRefused)
    assert refused.kind is TrialLedgerRefusal.WRITE_FAILED
    assert _read(tmp_path).lines == (line,)
    assert not (tmp_path / TRIAL_LEDGER_LOCK_PATH).exists()


def test_18_a_missing_ledger_is_never_created_and_an_empty_one_has_no_lines(
    tmp_path: Path,
) -> None:
    """無い台帳は `FILE_MISSING` で止まり、追記は何も作らない（ロックも作らない）。空のファイルは
    正当な0行の台帳（L0）。"""
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.FILE_MISSING, None)
    refused = append_trial_ledger_file(tmp_path, chain([started("a")])[0])
    assert isinstance(refused, TrialLedgerAppendRefused)
    assert refused.kind is TrialLedgerRefusal.READ_FAILED
    assert refused.read_failure is not None
    assert refused.read_failure.kind is TrialLedgerDefect.FILE_MISSING
    assert not ledger_path(tmp_path).exists()
    assert not (tmp_path / TRIAL_LEDGER_LOCK_PATH).exists()

    write_ledger(tmp_path, [])
    assert _read(tmp_path) == TrialLedgerContents(lines=(), torn_tail=False)


# --- #19 行の鎖と合流 ---------------------------------------------------------------


def test_19_merging_two_copies_extended_separately_is_stopped_by_the_chain(
    tmp_path: Path,
) -> None:
    """同じ末尾 X から2つの複製に別々に1行ずつ足して両方を並べると L3（`CHAIN_BROKEN`）で止まる。
    片方だけを伸ばした台帳（早送り）は通る。"""
    base = chain([started("x")])
    left = chain([started("a")], prev=base[-1].digest)
    right = chain([started("b")], prev=base[-1].digest)
    write_ledger(tmp_path, [*base, *left, *right])
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.CHAIN_BROKEN, 3)

    write_ledger(tmp_path, [*base, *left])
    assert _read(tmp_path).lines == (*base, *left)


def test_19_the_same_execution_in_two_copies_never_becomes_one_line(tmp_path: Path) -> None:
    """同じ実験を同じ入力で2つの複製に追記した開始の行は `execution_nonce` が違うのでバイト列が
    一致しない（git の合流が1行にまとめない）。並べれば鎖か主キーで止まる。"""
    base = chain([started("x")])
    first = chain([with_nonce(started("a"), "1" * 32)], prev=base[-1].digest)
    second = chain([with_nonce(started("a"), "2" * 32)], prev=base[-1].digest)
    assert ledger_line_bytes(first[0]) != ledger_line_bytes(second[0])
    write_ledger(tmp_path, [*base, *first, *second])
    assert _failure(tmp_path).kind in (
        TrialLedgerDefect.CHAIN_BROKEN,
        TrialLedgerDefect.DUPLICATE_KEY,
    )


def test_19_a_complete_last_line_whose_prev_disagrees_is_broken_not_torn(tmp_path: Path) -> None:
    """最後の行が完全で `prev` だけが直前の行と合わない台帳は書きかけではなく L3。"""
    lines = chain([started("a")])
    stray = chain([started("b")], prev=digest("elsewhere"))
    write_ledger(tmp_path, [*lines, *stray])
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.CHAIN_BROKEN, 2)


# --- #20 読込の検査の種類 --------------------------------------------------------------


def _entry_invalid(tmp_path: Path) -> list[TrialLedgerLine | bytes]:
    good = chain([started("a")])
    entry_json = json.loads(ledger_line_bytes(chain([started("b")], prev=good[-1].digest)[0]))
    entry_json["entry"]["unknown"] = 1
    raw = entry_json["entry"]
    bad = {
        "digest": digest({"entry": raw, "prev": good[-1].digest.hex}).hex,
        "entry": raw,
        "prev": good[-1].digest.hex,
    }
    return [*good, encode(bad) + b"\n"]


def _cases() -> dict[str, tuple[Sequence[TrialLedgerLine], TrialLedgerDefect, int]]:
    a = started("a")
    finished_a = finished(a)
    return {
        "L5": (
            chain([replace(a, verdict=SearchVerdict.INCOMPLETE)]),
            TrialLedgerDefect.EVENT_SHAPE,
            1,
        ),
        "L6": (chain([a, finished_a, finished_a]), TrialLedgerDefect.DUPLICATE_KEY, 3),
        "L7": (chain([started("a", 2)]), TrialLedgerDefect.EXECUTION_GAP, 1),
        "L8": (chain([started("b"), finished_a]), TrialLedgerDefect.ORPHAN_FINISHED, 2),
        "L9": (
            chain([a, replace(finished_a, trial_count=5)]),
            TrialLedgerDefect.INVARIANT_MISMATCH,
            2,
        ),
        "L10": (
            chain([a, finished(a, verdict=SearchVerdict.MEETS_STANDARD)]),
            TrialLedgerDefect.VERDICT_PURPOSE,
            2,
        ),
    }


@pytest.mark.parametrize("case", ["L5", "L6", "L7", "L8", "L9", "L10"])
def test_20_each_check_reports_its_kind_and_line(tmp_path: Path, case: str) -> None:
    """L5〜L10 のそれぞれに当たる台帳で、種類と行番号がその検査のものになる。"""
    lines, kind, number = _cases()[case]
    write_ledger(tmp_path, lines)
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (kind, number)


def test_20_an_entry_that_does_not_fit_the_type_is_entry_invalid(tmp_path: Path) -> None:
    """L4: 未知のキーを持つ行（ダイジェストは合う）は `ENTRY_INVALID`。"""
    write_ledger(tmp_path, _entry_invalid(tmp_path))
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.ENTRY_INVALID, 2)


def test_20_the_defect_nearest_the_top_of_the_file_is_returned(tmp_path: Path) -> None:
    """複数に当たる台帳では、ファイルの先頭に近い行の食い違いが返る。"""
    a = started("a")
    lines = chain([started("b", 2), a, replace(finished(a), trial_count=9)])
    write_ledger(tmp_path, [*lines, b"broken\n"])
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.EXECUTION_GAP, 1)


# --- #21 採番とロックと末尾の照合 -------------------------------------------------------


def test_21_the_execution_is_the_count_of_started_lines_plus_one(tmp_path: Path) -> None:
    a1 = started("a")
    lines = chain([a1, finished(a1), started("b"), started("a", 2)])
    assert next_execution(lines, experiment_id("a")) == 3
    assert next_execution(lines, experiment_id("b")) == 2
    assert next_execution(lines, experiment_id("c")) == 1


def test_21_a_lock_refuses_the_append_and_is_never_removed_automatically(tmp_path: Path) -> None:
    write_ledger(tmp_path, [])
    lock = tmp_path / TRIAL_LEDGER_LOCK_PATH
    lock.write_text("left by a stopped writer\n", encoding="utf-8")
    refused = append_trial_ledger_file(tmp_path, chain([started("a")])[0])
    assert isinstance(refused, TrialLedgerAppendRefused)
    assert refused.kind is TrialLedgerRefusal.LOCKED
    assert lock.read_text(encoding="utf-8") == "left by a stopped writer\n"
    assert ledger_path(tmp_path).read_bytes() == b""


def test_21_a_tail_that_changed_after_reading_refuses_and_leaves_no_lock(tmp_path: Path) -> None:
    """読んだ後に他の追記が入れば `TAIL_CHANGED` で何も書かない。断ったときはロックが残らない。"""
    write_ledger(tmp_path, [])
    stale = chain([started("a")])[0]  # 空の台帳を読んで組み立てた行（prev = null）
    other = chain([started("b")])[0]
    assert append_trial_ledger_file(tmp_path, other) == other
    before = ledger_path(tmp_path).read_bytes()
    refused = append_trial_ledger_file(tmp_path, stale)
    assert isinstance(refused, TrialLedgerAppendRefused)
    assert refused.kind is TrialLedgerRefusal.TAIL_CHANGED
    assert ledger_path(tmp_path).read_bytes() == before
    assert not (tmp_path / TRIAL_LEDGER_LOCK_PATH).exists()


# --- #23 途中停止の位置（台帳の側）---------------------------------------------------------


def test_23_a_and_c_a_complete_started_line_is_counted_and_a_left_lock_blocks(
    tmp_path: Path,
) -> None:
    """a: ロックを作った後に止まれば台帳は変わらずロックが残る（以後の追記は断られる）。
    c: 開始の行が完全に書けた後に止まれば、その行は数えられたまま残り、次の実行の採番は + 1。"""
    a1 = started("a")
    lines = chain([a1])
    write_ledger(tmp_path, lines)
    (tmp_path / TRIAL_LEDGER_LOCK_PATH).write_text("stopped\n", encoding="utf-8")
    refused = append_trial_ledger_file(tmp_path, chain([started("a", 2)], lines[-1].digest)[0])
    assert isinstance(refused, TrialLedgerAppendRefused)
    assert refused.kind is TrialLedgerRefusal.LOCKED
    (tmp_path / TRIAL_LEDGER_LOCK_PATH).unlink()
    contents = _read(tmp_path)
    assert next_execution(contents.lines, experiment_id("a")) == 2


# --- #24 結末の行の照合と不変項目 -------------------------------------------------------


def test_24_the_finished_line_copies_the_started_line_except_the_outcome_items() -> None:
    opening = started("a")
    closing = finished(opening, status=ExperimentStatus.FAILED_POST_RUN_CHECK)
    assert closing.event is TrialLedgerEvent.FINISHED
    # 形式版 2（2026-10-21 改訂。実装 PR の仮置き 55）: 最上位は実験の状態と組の判定で、
    # 頻度区分は組ごとの `results` に置き、最上位の `frequency_class` は空。
    assert (closing.status, closing.verdict, closing.frequency_class) == (
        ExperimentStatus.FAILED_POST_RUN_CHECK,
        SearchVerdict.INSUFFICIENT_EVIDENCE,
        None,
    )
    assert closing.results is not None
    assert closing.results.variants.standard.frequency_class == "LOW"
    assert (
        replace(
            closing,
            event=TrialLedgerEvent.STARTED,
            status=None,
            verdict=None,
            frequency_class=None,
            results=None,
        )
        == opening
    )


# --- #27〜#29 成果物からの逆照合と数え直し待ち ---------------------------------------------


def _binding(lines: list[TrialLedgerLine], index: int) -> TrialLedgerBinding:
    entry = lines[index].entry
    return TrialLedgerBinding(
        schema_version=1,
        experiment_id=entry.experiment_id,
        execution=entry.execution,
        started_line_digest=lines[index].digest,
    )


def test_27_a_binding_whose_started_line_is_gone_stops_l11() -> None:
    """片方の側だけを残して合流を解消した台帳は L0〜L10 を通るが、捨てた側の束縛の記録が
    残っていれば L11（数え直し待ち）で止まる。"""
    kept = chain([started("a")])
    dropped = chain([started("b")])
    bindings = [
        ("runs/experiments/exp_a/v1/search/ledger_execution.json", _binding(kept, 0)),
        ("runs/experiments/exp_b/v1/search/ledger_execution.json", _binding(dropped, 0)),
    ]
    assert unmatched_binding(kept, bindings, None) is not None
    assert unmatched_binding(kept, bindings[:1], None) is None
    unreadable = [("runs/experiments/exp_c/v1/search/ledger_execution.json", "not JSON")]
    assert unmatched_binding(kept, unreadable, None) is not None


def test_28_the_pending_versions_themselves_pass_and_do_not_block_each_other() -> None:
    """数え直し待ちの版自身の再実行は通る（ほかの版が数え直し待ちでも）。"""
    ledger: list[TrialLedgerLine] = []
    x = chain([started("x")])
    y = chain([started("y")])
    bindings = [
        ("runs/experiments/exp_x/v1/search.1/ledger_execution.json", _binding(x, 0)),
        ("runs/experiments/exp_y/v1/search/ledger_execution.json", _binding(y, 0)),
    ]
    assert unmatched_binding(ledger, bindings, "runs/experiments/exp_x/v1") is None
    assert unmatched_binding(ledger, bindings, "runs/experiments/exp_y/v1") is None
    found = unmatched_binding(ledger, bindings, "runs/experiments/exp_z/v1")
    assert found is not None and found[0].startswith("runs/experiments/exp_x/v1/")


def _write_binding(path: Path, binding: TrialLedgerBinding) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(json.loads(encode(binding))), encoding="utf-8")


def test_29_only_the_newest_generation_with_a_binding_is_compared(tmp_path: Path) -> None:
    """束縛の記録がある最も新しい世代だけを照合する: 今の世代に記録があればそれ、無ければ退避した
    世代のうち最大の番号のもの。古い世代の記録が合わなくても止まらない（限界の (c)）。"""
    ledger = chain([started("a"), started("a", 2)])
    version = tmp_path / "runs/experiments/exp_a/v1"
    stale = TrialLedgerBinding(
        schema_version=1,
        experiment_id=experiment_id("a"),
        execution=1,
        started_line_digest=digest("discarded"),
    )
    _write_binding(version / "search.1/ledger_execution.json", stale)
    _write_binding(version / "search.2/ledger_execution.json", _binding(ledger, 1))
    (version / "search.3").mkdir()  # 束縛の記録の無い世代（開始の行の前に止まった）
    records = read_ledger_binding_records(tmp_path)
    assert [path for path, _ in records] == [
        "runs/experiments/exp_a/v1/search.2/ledger_execution.json"
    ]
    bindings = [
        (path, record if isinstance(record, TrialLedgerBinding) else record.detail)
        for path, record in records
    ]
    assert unmatched_binding(ledger, bindings, None) is None

    _write_binding(version / "search/ledger_execution.json", stale)
    records = read_ledger_binding_records(tmp_path)
    assert [path for path, _ in records] == [
        "runs/experiments/exp_a/v1/search/ledger_execution.json"
    ]


def test_29_an_unreadable_binding_is_a_pending_version(tmp_path: Path) -> None:
    path = tmp_path / "runs/experiments/exp_a/v1/search/ledger_execution.json"
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    records = read_ledger_binding_records(tmp_path)
    assert len(records) == 1
    _, record = records[0]
    assert isinstance(record, TrialLedgerReadFailure)
    assert record.kind is TrialLedgerDefect.UNMATCHED_BINDING


def test_20_a_verdict_made_by_step_4_for_its_purpose_passes_l10(tmp_path: Path) -> None:
    """用途が `STANDARD` の実行の結末の行の `MEETS_STANDARD` は L10 を通る（正の例）。"""
    opening = started("a", purpose=StandardPurpose.STANDARD)
    lines = chain([opening, finished(opening, verdict=SearchVerdict.MEETS_STANDARD)])
    write_ledger(tmp_path, lines)
    contents = _read(tmp_path)
    assert last_digest(contents.lines) == lines[-1].digest


# --- 行の形式版 3 と事前スクリーニングの行（D46 第6.3節。人間の決定 2026-12-24）-------------------


def _screening_finished(
    result: ScreeningLedgerResult = ScreeningLedgerResult.DISPLAY_ONLY,
) -> TrialLedgerEntryV3:
    return finished_screening_entry(
        screening_started("a"), result=result, artifact_digest=digest("screening.json")
    )


@pytest.mark.parametrize("written", [version_2, version_3, version_4])
def test_old_lines_are_read_as_written_and_counted_with_the_new_lines(
    tmp_path: Path, written: Callable[[TrialLedgerEntry], TrialLedgerEntry]
) -> None:
    """版 2〜4 の行は書いたときの形のまま読み、バイトもハッシュ値も変えない。いま書く形の行を
    同じ鎖に足せる。"""
    old = written(started("a"))
    kept = chain([old, written(finished(started("a")))])
    path = write_ledger(tmp_path, kept)
    before = path.read_bytes()
    added = chain([screening_started("a"), started("a", 2)], prev=kept[-1].digest)
    for line in added:
        assert append_trial_ledger_file(tmp_path, line) == line
    assert path.read_bytes().startswith(before)
    contents = _read(tmp_path)
    assert contents.lines == (*kept, *added)
    assert type(contents.lines[0].entry) is type(old)
    assert (b'"kind"' in before) is (written is not version_2)
    assert next_execution(contents.lines, experiment_id("a")) == 3
    counts = count_prior_executions(contents.lines, added[-1])
    assert [item.kind for item in counts.same_strategy] == [
        LedgerRowKind.SEARCH,
        LedgerRowKind.SCREENING,
    ]


@pytest.mark.parametrize("version", [1, 4, 5, 7, 8, True, "3", None])
def test_an_unknown_row_version_is_entry_invalid(tmp_path: Path, version: object) -> None:
    raw = json.loads(ledger_line_bytes(chain([started("a")])[0]))["entry"]
    raw["schema_version"] = version
    body = {"digest": digest({"entry": raw, "prev": None}).hex, "entry": raw, "prev": None}
    write_ledger(tmp_path, [encode(body) + b"\n"])
    assert _failure(tmp_path).kind is TrialLedgerDefect.ENTRY_INVALID


def test_the_kind_of_a_row_comes_from_the_column_or_the_old_names() -> None:
    named = replace(started("a"), experiment_name="baseline_x", kind=LedgerRowKind.BASELINE)
    assert ledger_kind(version_2(started("a"))) is LedgerRowKind.SEARCH
    assert ledger_kind(version_2(named)) is LedgerRowKind.BASELINE
    # 版 2 の行に事前スクリーニングは無い（名前が偶然同じ頭でも探索と読む）。
    assert ledger_kind(version_2(screening_started("a"))) is LedgerRowKind.SEARCH
    assert ledger_kind(screening_started("a")) is LedgerRowKind.SCREENING
    assert ledger_kind_of_names("exp", "baseline_ema") is LedgerRowKind.BASELINE


@pytest.mark.parametrize("result", list(ScreeningLedgerResult))
def test_a_screening_with_any_of_the_five_results_is_read_back(
    tmp_path: Path, result: ScreeningLedgerResult
) -> None:
    lines = chain([screening_started("a"), _screening_finished(result)])
    write_ledger(tmp_path, lines)
    assert _read(tmp_path).lines == tuple(lines)
    assert screening_result_of(lines[1]) is result and screening_result_of(lines[0]) is None


def _screening_shapes() -> dict[str, list[TrialLedgerEntry]]:
    opening, closing = screening_started("a"), _screening_finished()
    judged = finished(started("a"))
    assert isinstance(judged, TrialLedgerEntryV3)
    return {
        "a kind that the names do not give": [replace(opening, kind=LedgerRowKind.SEARCH)],
        "a name that the kind does not give": [replace(started("a"), kind=LedgerRowKind.SCREENING)],
        "a baseline name of another kind": [replace(started("a"), experiment_name="baseline_x")],
        "a start with a result": [
            replace(opening, screening_result=ScreeningLedgerResult.DISPLAY_ONLY)
        ],
        "a finish without a result": [opening, replace(closing, screening_result=None)],
        "a finish without the digest": [opening, replace(closing, screening_artifact_digest=None)],
        "a finish with a verdict": [opening, replace(closing, verdict=SearchVerdict.INCOMPLETE)],
        "a finish with paired results": [opening, replace(closing, results=judged.results)],
        "a finish without the status": [opening, replace(closing, status=None)],
        "a search with a screening result": [
            started("a"),
            replace(judged, screening_result=ScreeningLedgerResult.PASS),
        ],
    }


@pytest.mark.parametrize("case", list(_screening_shapes()))
def test_the_shape_of_a_screening_row_is_checked_by_l5(tmp_path: Path, case: str) -> None:
    entries = _screening_shapes()[case]
    write_ledger(tmp_path, chain(entries))
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.EVENT_SHAPE, len(entries))


# --- 行の形式版 4 と、実行していない候補の組（D68 §3.3。決定 D68-2 = A）--------------------------


def test_version_4_lines_are_read_with_and_without_the_candidate(tmp_path: Path) -> None:
    """版 2・3・4 の行を同じ鎖で読む。版 4 の終わりの行は、候補の組の結果があっても無くてもよい。
    CI の台帳の検査も同じ読み口なので通る。"""
    first, second = started("b"), started("b", 2)
    lines = chain(
        [
            version_2(started("a")),
            version_3(started("a", 2)),
            version_3(finished(started("a", 2))),
            version_4(first),
            version_4(finished(first)),
            version_4(second),
            version_4(without_candidate(finished(second))),
        ]
    )
    path = write_ledger(tmp_path, lines)
    contents = _read(tmp_path)
    assert contents.lines == tuple(lines)
    entry = contents.lines[-1].entry
    assert type(entry) is TrialLedgerEntryV4 and entry.kind is LedgerRowKind.SEARCH
    assert entry.results is not None and entry.results.variants.candidate is None
    assert b'"candidate":null' in ledger_line_bytes(lines[-1])
    assert ledgers.LEDGERS[0][2](path.read_bytes()) is None
    counts = count_prior_executions(contents.lines, lines[5])
    assert [item.verdict for item in counts.same_strategy] == [
        None,
        SearchVerdict.INSUFFICIENT_EVIDENCE,
        SearchVerdict.INSUFFICIENT_EVIDENCE,
    ]


def _refused_without_candidate() -> dict[str, list[TrialLedgerEntry]]:
    opening = started("a", purpose=StandardPurpose.STANDARD)
    checked = started("a")
    baseline = replace(started("a"), experiment_name="baseline_x", kind=LedgerRowKind.BASELINE)
    named = replace(started("a"), strategy_id="baseline_x", kind=LedgerRowKind.BASELINE)
    old = without_candidate(finished(started("a")))
    assert old.results is not None
    short = without_candidate(finished(opening))
    assert short.results is not None
    return {
        "it meets the standard": [
            opening,
            without_candidate(finished(opening, verdict=SearchVerdict.MEETS_STANDARD)),
        ],
        "it meets every condition of a mechanism check": [
            checked,
            without_candidate(finished(checked, verdict=SearchVerdict.MET_IN_MECHANISM_CHECK)),
        ],
        "a baseline experiment": [baseline, without_candidate(finished(baseline))],
        "a baseline strategy": [named, without_candidate(finished(named))],
        "a version 3 line": [
            version_3(started("a")),
            replace(version_3(finished(started("a"))), results=old.results),
        ],
        "a version 2 line": [
            version_2(started("a")),
            replace(version_2(finished(started("a"))), results=old.results),
        ],
        "a verdict other than the standard variant": [
            opening,
            replace(short, verdict=SearchVerdict.BELOW_STANDARD),
        ],
        "a split": [
            opening,
            replace(short, results=LedgerResults(True, None, variants=short.results.variants)),
        ],
        "a hold": [
            opening,
            replace(short, results=LedgerResults(False, True, variants=short.results.variants)),
        ],
    }


@pytest.mark.parametrize("case", list(_refused_without_candidate()))
def test_a_line_that_needs_the_candidate_is_refused_without_it(tmp_path: Path, case: str) -> None:
    write_ledger(tmp_path, chain(_refused_without_candidate()[case]))
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.EVENT_SHAPE, 2), failure


def test_a_baseline_with_both_variants_and_the_basis_of_both_are_still_required(
    tmp_path: Path,
) -> None:
    """比較の基準の版 4 の行は両組そろえば読める。比較の前提は、実行していない組の分も要る。"""
    opening = replace(started("a"), experiment_name="baseline_x", kind=LedgerRowKind.BASELINE)
    lines = chain([opening, finished(opening)])
    write_ledger(tmp_path, lines)
    assert _read(tmp_path).lines == tuple(lines)

    raw = json.loads(ledger_line_bytes(chain([started("a")])[0]))["entry"]
    raw["basis"]["candidate"] = None
    body = {"digest": digest({"entry": raw, "prev": None}).hex, "entry": raw, "prev": None}
    write_ledger(tmp_path, [encode(body) + b"\n"])
    assert _failure(tmp_path).kind is TrialLedgerDefect.ENTRY_INVALID


def test_the_finish_of_a_screening_keeps_the_items_of_its_start(tmp_path: Path) -> None:
    """L9 は事前スクリーニングの行にも同じに当たる（変わってよいのは状態・結果・要約値だけ）。"""
    lines = chain([screening_started("a"), replace(_screening_finished(), trial_count=5)])
    write_ledger(tmp_path, lines)
    assert _failure(tmp_path).kind is TrialLedgerDefect.INVARIANT_MISMATCH
    mixed = chain([version_2(started("a")), finished(started("a"))])
    write_ledger(tmp_path, mixed)
    assert _failure(tmp_path).kind is TrialLedgerDefect.INVARIANT_MISMATCH


def test_the_screening_identity_depends_on_its_five_materials() -> None:
    interval = started("a").validation_intervals[0]
    later = Interval(start=interval.start, end=interval.end + timedelta(days=1))
    plan = SearchPlan(kind=SearchPlanKind.NONE, axes=(), max_trials=1)
    grid = SearchPlan(
        kind=SearchPlanKind.GRID,
        axes=(ParameterAxis("ema", "period", (IntValue(10), IntValue(20))),),
        max_trials=2,
    )
    base: dict[str, Any] = {
        "experiment_name": "exp",
        "experiment_version": 1,
        "screening_version": 1,
        "plan": plan,
        "period": interval,
    }
    same = screening_ledger_experiment_id(**base)
    assert same == screening_ledger_experiment_id(**base)
    changes: list[dict[str, Any]] = [
        {"experiment_name": "other"},
        {"experiment_version": 2},
        {"screening_version": 2},
        {"plan": grid},
        {"period": later},
    ]
    ids = {screening_ledger_experiment_id(**{**base, **change}) for change in changes}
    assert len(ids) == len(changes) and same not in ids


# --- 比較の前提の 3 項目と、行の形式版 6・7（D09 §3・§10.12.6。人間の決定 2026-12-31）------------

_ADDED: Final = ("conversion_snapshot_ref", "swap_table_ref", "spread_table_ref")


def _raw_entry(entry: TrialLedgerEntry) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(ledger_line_bytes(chain([entry])[0]))["entry"]
    return found


@pytest.mark.parametrize(
    ("entry", "older", "versions"),
    [
        (with_refs(started("a")), version_4, (6, 4)),
        (with_refs(finished(started("a"))), version_4, (6, 4)),
        (with_refs(screening_started("a")), version_4, (6, 4)),
        (with_refs(stage_started("a")), version_5, (7, 5)),
    ],
)
def test_the_new_rows_add_only_the_version_and_the_three_items(
    entry: TrialLedgerEntry,
    older: Callable[[TrialLedgerEntry], TrialLedgerEntry],
    versions: tuple[int, int],
) -> None:
    """新しい形と前の形の違いは、版の番号と比較の前提の 3 項目だけ。"""
    new, old = _raw_entry(entry), _raw_entry(older(entry))
    assert (new["schema_version"], old["schema_version"]) == versions
    for variant in ("standard", "candidate"):
        for name in _ADDED:
            assert name not in old["basis"][variant]
            assert new["basis"][variant].pop(name) is not None
    new["schema_version"] = old["schema_version"]
    assert new == old


def test_old_and_new_rows_are_read_and_counted_together(tmp_path: Path) -> None:
    """版 2〜7 の行を同じ鎖で読む。前の行は 3 項目の欄が無い型のまま、使っていない行は `None`。
    数え方は 3 項目の値と行の形の版によらない。CI の台帳の検査も同じ読み口なので通る。"""
    used = with_refs(started("a", 5))
    entries = [
        version_2(started("a")),
        version_3(started("a", 2)),
        version_4(started("a", 3)),
        version_5(stage_started("a")),
        started("a", 4),
        used,
        with_refs(finished(started("a", 5))),
        with_refs(stage_started("a", 2)),
    ]
    lines = chain(entries)
    path = write_ledger(tmp_path, lines)
    contents = _read(tmp_path)
    assert contents.lines == tuple(lines)
    assert [line.entry.schema_version for line in contents.lines] == [2, 3, 4, 5, 6, 6, 6, 7]
    kinds = [type(line.entry.basis.standard) for line in contents.lines]
    assert kinds == [ComparisonBasis] * 4 + [ComparisonBasisV6] * 4
    plain = contents.lines[4].entry.basis.standard
    assert [getattr(plain, name) for name in _ADDED] == [None] * 3
    assert contents.lines[5].entry.basis == used.basis
    assert ledgers.LEDGERS[0][2](path.read_bytes()) is None
    assert next_execution(contents.lines, experiment_id("a")) == 6
    counts = count_prior_executions(contents.lines, lines[5])
    assert (counts.overlapping_executions, counts.overlapping_trials) == (5, 4 * 4 + 1)
    assert len(counts.same_strategy) == 4


def test_a_row_and_its_basis_have_the_same_version() -> None:
    """行の形の版と比較の前提の型が食い違う行は作れない。"""
    new, old = started("a"), version_4(started("a"))
    for entry, other in ((new, old), (old, new)):
        with pytest.raises(KernelValueError, match="holds a ComparisonBasis"):
            replace(entry, basis=other.basis)


@pytest.mark.parametrize("name", _ADDED)
def test_a_new_row_without_one_of_the_three_items_is_refused(tmp_path: Path, name: str) -> None:
    """新しい形の行は、使っていない項目も `null` と書く。欄ごと無い行・別の型の値は読まない。"""
    for change in ("drop", "wrong"):
        raw = _raw_entry(started("a"))
        if change == "drop":
            del raw["basis"]["standard"][name]
        else:
            raw["basis"]["standard"][name] = "text"
        body = {"digest": digest({"entry": raw, "prev": None}).hex, "entry": raw, "prev": None}
        write_ledger(tmp_path, [encode(body) + b"\n"])
        assert _failure(tmp_path).kind is TrialLedgerDefect.ENTRY_INVALID


# --- 段の比較の行（形式版 5・7。D45 §4.7・§20.6。決定 B2-3・B2-20）------------------------------


def _stage_finished(opening: TrialLedgerEntryV5) -> TrialLedgerEntryV5:
    return finished_stage_entry(
        opening, result=StageLedgerResult.AVAILABLE, result_digest=digest("stage result")
    )


def test_the_two_lines_of_a_stage_are_read_with_the_older_versions(tmp_path: Path) -> None:
    """段の行は、版 2〜4 の行と同じ鎖で読む。累計には実行 1・試行 1 として入り、同じ戦略の実行には
    入らない。CI の台帳の検査も同じ読み口なので通る。"""
    opening = stage_started("a")
    later = started("a", 3)
    lines = chain(
        [
            version_2(started("a")),
            version_3(started("a", 2)),
            opening,
            _stage_finished(opening),
            later,
        ]
    )
    path = write_ledger(tmp_path, lines)
    contents = _read(tmp_path)
    assert contents.lines == tuple(lines)
    closing = contents.lines[3].entry
    assert isinstance(closing, TrialLedgerEntryV5) and closing.kind is LedgerRowKind.STAGE
    assert closing.stage_variants == (Variant.STANDARD,) and closing.verdict is None
    assert closing.stage_result_digest == digest("stage result")
    assert ledgers.LEDGERS[0][2](path.read_bytes()) is None
    counts = count_prior_executions(contents.lines, lines[4])
    assert (counts.overlapping_executions, counts.overlapping_trials) == (3, 4 + 4 + 1)
    assert len(counts.same_strategy) == 2


def test_a_failed_stage_is_told_from_the_ledger_alone(tmp_path: Path) -> None:
    """計算が失敗した段は、状態は「完了」のまま、終わり方の欄が「出せない」になる。"""
    opening = stage_started("a")
    closing = finished_stage_entry(
        opening, result=StageLedgerResult.UNAVAILABLE, result_digest=digest("failed result")
    )
    write_ledger(tmp_path, chain([opening, closing]))
    read = _read(tmp_path).lines
    assert read[1].entry.status is ExperimentStatus.COMPLETED
    assert stage_result_of(read[1]) is StageLedgerResult.UNAVAILABLE
    assert stage_result_of(read[0]) is None


def test_only_the_stage_rows_have_the_stage_columns() -> None:
    """段の欄を持つのは段の行だけ（探索・基準・事前スクリーニングの行は持たない）。"""
    assert type(started("a")) is TrialLedgerEntryV6
    assert b"stage_variants" not in ledger_line_bytes(chain([started("a")])[0])


def _stage_shapes() -> dict[str, list[TrialLedgerEntry]]:
    opening = stage_started("a")
    closing = _stage_finished(opening)
    search = started("a")
    return {
        "a name without the prefix": [replace(opening, experiment_name="exp_a")],
        "a search named as a stage": [replace(search, experiment_name="stage_exp_a")],
        "a stage in the schema version of the other rows": [
            replace(search, experiment_name="stage_exp_a", kind=LedgerRowKind.STAGE)
        ],
        "a start with a result": [replace(opening, stage_result_digest=digest("early"))],
        "a finish without a result": [opening, replace(closing, stage_result_digest=None)],
        "a start with an ending": [replace(opening, stage_result=StageLedgerResult.UNAVAILABLE)],
        "a finish without an ending": [opening, replace(closing, stage_result=None)],
        "a finish without a status": [opening, replace(closing, status=None)],
        "a verdict": [opening, replace(closing, verdict=SearchVerdict.INSUFFICIENT_EVIDENCE)],
        "a screening result": [
            opening,
            replace(closing, screening_result=ScreeningLedgerResult.PASS),
        ],
        "more than one trial": [replace(opening, trial_count=4)],
    }


@pytest.mark.parametrize("case", list(_stage_shapes()))
def test_the_shape_of_a_stage_row_is_checked_by_l5(tmp_path: Path, case: str) -> None:
    entries = _stage_shapes()[case]
    write_ledger(tmp_path, chain(entries))
    failure = _failure(tmp_path)
    assert (failure.kind, failure.line_number) == (TrialLedgerDefect.EVENT_SHAPE, len(entries))


def test_the_finish_of_a_stage_keeps_the_variants_of_its_start(tmp_path: Path) -> None:
    opening = stage_started("a")
    write_ledger(
        tmp_path, chain([opening, replace(_stage_finished(opening), stage_variants=VARIANTS)])
    )
    assert _failure(tmp_path).kind is TrialLedgerDefect.INVARIANT_MISMATCH


def test_a_stage_is_never_the_origin_of_a_lineage() -> None:
    lines = chain([stage_started("a")])
    entry = lines[0].entry
    source = LineageSource(entry.experiment_id, entry.execution)
    found = lineage_of(lines, source, (), None)
    assert isinstance(found, str) and "stage of a card" in found


def test_the_identity_of_a_stage_depends_on_its_four_materials() -> None:
    strategy = started("a").basis.standard.strategy_ref
    base: dict[str, Any] = {
        "card": experiment_id("a"),
        "card_outcome": digest("outcome"),
        "stage": "stage0",
        "strategy": strategy,
    }
    changes: list[dict[str, Any]] = [
        {},
        {"card": experiment_id("b")},
        {"card_outcome": digest("another outcome")},
        {"stage": "stage1"},
        {"strategy": replace(strategy, digest=digest("another strategy"))},
    ]
    assert len({stage_ledger_experiment_id(**{**base, **change}) for change in changes}) == 5
