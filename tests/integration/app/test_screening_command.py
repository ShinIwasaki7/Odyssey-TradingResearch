"""事前スクリーニングのコマンド `experiment screen` の結合テスト（人工データ。D46 の実装 PR 2）。

T02 の人工データの作業場（足の 4 本値は取引が起きる人工の価格表 `trending_bars`。取引の診断の
結合テストと同じ）で、テスト用の研究ポリシー版 3（2 fold。**テスト用であり研究ポリシーではない**）を
指す 1 試行の探索の実験に、事前スクリーニングを当てる。T02 の snapshot には 1 分足の系列が無いので、
1 分足の
読み口だけを「15 分足を読んで 1 分ごとに同じ 4 本値の足に分けたもの」に差し替える（人工。読みの
制限は本物の読み口を通る）。1 時間足は snapshot の 1 時間足をそのまま読む。

確かめること:

- 成果物 `screening.json`・`screening.md` が書かれ、合図の数が判断履歴の注文の要求の数と一致する
  （D46 §11 の PR 2 のテスト）。
  事前スクリーニングの run は探索の実験の同じ単位（標準の組・最初の選定区間・
  試行 0）と同じ識別子になる。
- 判断履歴の作業場は消え、成果物の保存先には 2 つのファイルだけが残る。`runs/<run_id>/` は作らない
  （§11.1 の S-7）。
- 先読みの検査の 3: 1 分足と 1 時間足の読み口へは、事前スクリーニングの期間（最初の選定区間）だけを
  要求する。
- 先読みの検査の 4: 事前スクリーニングの成果物を版の保存先に置いてから探索の実験を実行しても、
  全単位の
  run の識別子と結果のダイジェスト・判定が、事前スクリーニングの無い実行と同じ。
- 同じ保存先に 2 回目を実行すると、何も書かずに拒否する。
- 試行台帳（D46 第6.3節）: 開始の行は最初の run の前に、終わりの行は `screening.json` の後に入る。
  両方の組の比較の前提は本番の行と同じ値で、候補の組の足は開かない。開始の行を書けなければ run を
  始めず、終わりの行を書けなければ失敗（終了コード 1）になる。

人工データだけを使う（実価格・成績の値は確かめない。件数・識別子・構造だけを見る）。
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import main
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters import fs_store
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_LOCK_PATH,
    TRIAL_LEDGER_PATH,
    FileSystemResultRepository,
    read_experiment_outcome,
    read_trial_ledger_file,
    read_unit_records,
)
from odyssey_fx.evaluation.application.ports import (
    MinuteBars,
    MinuteBarsUnavailable,
    TrialLedgerContents,
)
from odyssey_fx.evaluation.application.screening_stage import entry_signals
from odyssey_fx.evaluation.domain.experiment import ExperimentStatus
from odyssey_fx.evaluation.domain.search import (
    LedgerRowKind,
    ScreeningLedgerResult,
    TrialLedgerEntryV6,
    TrialLedgerEvent,
    TrialPhase,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from odyssey_fx.marketdata.domain.bar import Bar
from tests.fixtures.acceptance import t02_workspace
from tests.fixtures.acceptance.t02_run import raw_bars
from tests.fixtures.acceptance.t02_workspace import T02Workspace, accept_candidate, build_workspace
from tests.fixtures.evaluation.search_experiments import (
    _run,
    install_policy_v3,
    write_search_experiment,
)
from tests.integration.app.test_search_artifact_identity_trending import trending_bars

ONE_TRIAL: Final = (
    "    - {instance: m15_ema, parameter: period, values: [10]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10]}"
)
_NAME: Final = "screening"
#: テスト用の 2 fold の最初の選定区間（fold 0 の選定区間。どの検証区間にも入らない）。
PERIOD: Final = Interval(
    UtcTime.parse("2015-01-04T22:00:00Z"), UtcTime.parse("2015-01-08T22:00:00Z")
)
_ONE_MINUTE: Final = timedelta(minutes=1)
_REAL_MINUTE_BARS: Final = composition._SearchMinuteBars.minute_bars
#: 事前スクリーニングの読み口への要求（時間足の名前・組・bounds・window）。
_CALLS: list[tuple[str, Variant, Interval, Interval]] = []


def _split(bar: Bar, published: UtcTime) -> tuple[Bar, ...]:
    """15 分足を、同じ 4 本値の 1 分足 15 本に分ける（人工。公開の遅れは元の足と同じ）。"""
    delay = published - bar.bar_end
    count = (bar.bar_end - bar.bar_start) // _ONE_MINUTE
    made: list[Bar] = []
    for index in range(count):
        start = bar.bar_start + _ONE_MINUTE * index
        interval = Interval(start, start + _ONE_MINUTE)
        made.append(replace(bar, interval=interval, available_at=interval.end + delay))
    return tuple(made)


def _patched_minute_bars(
    self: composition._SearchMinuteBars, variant: Variant, bounds: Interval, window: Interval
) -> MinuteBars | MinuteBarsUnavailable:
    """1 分足の要求だけを、本物の読み口で読んだ 15 分足を 1 分足に分けたものに差し替える。"""
    _CALLS.append((self.timeframe_id, variant, bounds, window))
    if self.timeframe_id != "1m":
        return _REAL_MINUTE_BARS(self, variant, bounds, window)
    quarter = replace(self, timeframe_id="15m")
    read = _REAL_MINUTE_BARS(quarter, variant, bounds, window)
    if not isinstance(read, MinuteBars):
        return read
    minutes = tuple(minute for bar in read.bars for minute in _split(bar, read.published_at(bar)))
    published = {minute.bar_start: minute.available_at for minute in minutes}
    return replace(
        read, bars=minutes, unrecorded=(), published_at=lambda bar: published[bar.bar_start]
    )


def _call(argv: list[str]) -> tuple[int, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(argv)
    return code, stdout.getvalue() + stderr.getvalue()


def _screen(workspace: T02Workspace, experiment: Path, out: Path) -> tuple[int, str]:
    return _call(
        [
            "experiment",
            "screen",
            "--experiment",
            str(experiment),
            "--snapshots",
            str(workspace.repo / "data/snapshots"),
            "--out",
            str(out),
            "--card",
            "c_test_screening_card",
            "--attempt",
            "1",
            "--launch-id",
            "launch-test",
            "--repo-root",
            str(workspace.repo),
        ]
    )


@dataclass(frozen=True)
class _Setup:
    workspace: T02Workspace
    experiment: Path
    plain: Path
    screened: Path
    attempt: Path
    screen_code: int
    screen_output: str
    calls: tuple[tuple[str, Variant, Interval, Interval], ...]
    run_codes: tuple[int, int]


def _version(out: Path) -> Path:
    return out / f"runs/experiments/{_NAME}/v1"


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory) -> _Setup:
    root = tmp_path_factory.mktemp("screening-command")
    sealed = t02_workspace.sealed_raw_bars
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(t02_workspace, "raw_bars", lambda: trending_bars(raw_bars()))
        patch.setattr(t02_workspace, "sealed_raw_bars", lambda: trending_bars(sealed()))
        workspace = build_workspace(root)
        candidate = accept_candidate(workspace, root / "candidate")
    install_policy_v3(workspace.repo, meets=True)
    ledger = workspace.repo / "research" / "trial_ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_bytes(b"")
    experiment = write_search_experiment(
        workspace.repo,
        f"{_NAME}.yaml",
        experiment_id=_NAME,
        policy_version=3,
        axes=ONE_TRIAL,
        max_trials=1,
        candidate_snapshot=candidate,
    )
    plain = root / "plain"
    screened = root / "screened"
    # Voyager Research Engine の保存先（版の保存先の screening/attempts/<試み>/）に
    # 事前スクリーニングの成果物を先に置く。
    attempt = _version(screened) / "screening/attempts/1"
    _CALLS.clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(composition._SearchMinuteBars, "minute_bars", _patched_minute_bars)
        screen_code, screen_output = _screen(workspace, experiment, attempt)
        calls = tuple(_CALLS)
        plain_code, _ = _run(workspace, experiment, plain)
        screened_code, _ = _run(workspace, experiment, screened)
    return _Setup(
        workspace=workspace,
        experiment=experiment,
        plain=plain,
        screened=screened,
        attempt=attempt,
        screen_code=screen_code,
        screen_output=screen_output,
        calls=calls,
        run_codes=(plain_code, screened_code),
    )


def _ledger_entries(repo: Path) -> list[TrialLedgerEntryV6]:
    contents = read_trial_ledger_file(repo / TRIAL_LEDGER_PATH)
    assert isinstance(contents, TrialLedgerContents), contents
    entries = [line.entry for line in contents.lines]
    assert all(isinstance(entry, TrialLedgerEntryV6) for entry in entries)
    return [entry for entry in entries if isinstance(entry, TrialLedgerEntryV6)]


def _artifact(setup: _Setup) -> dict[str, object]:
    data = json.loads((setup.attempt / "screening.json").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_the_command_writes_both_files_and_only_them(setup: _Setup) -> None:
    assert setup.screen_code == 0, setup.screen_output
    assert sorted(path.name for path in setup.attempt.iterdir()) == [
        "screening.json",
        "screening.md",
    ]
    data = _artifact(setup)
    assert data["status"] == "AVAILABLE", data["unavailable_reason"]
    assert data["period"] == {"start": str(PERIOD.start), "end": str(PERIOD.end)}
    assert data["variant"] == "standard" and data["verdict"] == "DISPLAY_ONLY"
    assert data["attempt"] == 1 and data["launch_id"] == "launch-test"
    assert "前さばきの時間: " in setup.screen_output and "最大メモリ: " in setup.screen_output
    text = (setup.attempt / "screening.md").read_text(encoding="utf-8")
    assert text.startswith("# 事前スクリーニング（判定に使わない）")


def test_the_signals_are_the_entry_requests_of_the_same_unit_run(setup: _Setup) -> None:
    assert setup.run_codes == (0, 0)
    _, runs = read_unit_records(_version(setup.plain), Variant.STANDARD)
    record = runs[
        TrialUnitKey(variant=Variant.STANDARD, fold_index=0, phase=TrialPhase.TRAIN, trial_index=0)
    ]
    signals = entry_signals(FileSystemResultRepository(root=setup.plain), record.run_id)
    assert not isinstance(signals, str)
    data = _artifact(setup)
    trials = data["trials"]
    assert isinstance(trials, list) and len(trials) == 1
    trial = trials[0]
    # 事前スクリーニングの run は探索の実験の同じ単位と同じ設定なので、同じ識別子になる。
    assert trial["run_id"] == str(record.run_id)
    assert trial["entry_request_count"] == len(signals) > 0
    assert trial["signal_count"] + trial["outside_period_count"] == len(signals)


def test_the_screening_leaves_no_run_directory(setup: _Setup) -> None:
    # 版の保存先の下には事前スクリーニングの保存先だけがあり、runs/<run_id>/ も作業場も残らない。
    screened_runs = sorted(path.name for path in (setup.screened / "runs").iterdir())
    plain_runs = sorted(path.name for path in (setup.plain / "runs").iterdir())
    assert screened_runs == plain_runs
    assert not any(path.name.startswith(".screening-work-") for path in setup.attempt.iterdir())


def test_the_screening_reads_only_its_period(setup: _Setup) -> None:
    assert {(name, variant) for name, variant, _, _ in setup.calls} == {
        ("1m", Variant.STANDARD),
        ("1h", Variant.STANDARD),
    }
    assert all(bounds == window == PERIOD for _, _, bounds, window in setup.calls)


def test_a_screening_beforehand_changes_no_search_result(setup: _Setup) -> None:
    for variant in VARIANTS:
        _, before = read_unit_records(_version(setup.plain), variant)
        _, after = read_unit_records(_version(setup.screened), variant)
        assert before  # どちらの組も計算している
        assert {key: (item.run_id, item.result_digest) for key, item in after.items()} == {
            key: (item.run_id, item.result_digest) for key, item in before.items()
        }
    plain = read_experiment_outcome(_version(setup.plain))
    screened = read_experiment_outcome(_version(setup.screened))
    assert plain is not None and screened is not None
    assert plain.search is not None and screened.search is not None
    assert screened.search.verdict == plain.search.verdict
    assert screened.experiment_id == plain.experiment_id


def test_a_second_screening_into_the_same_place_is_refused(setup: _Setup) -> None:
    before = (setup.attempt / "screening.json").read_bytes()
    code, output = _screen(setup.workspace, setup.experiment, setup.attempt)
    assert code == 1 and "拒否: " in output
    assert (setup.attempt / "screening.json").read_bytes() == before


def test_the_ledger_has_the_two_lines_of_the_screening_before_the_search(setup: _Setup) -> None:
    entries = _ledger_entries(setup.workspace.repo)
    kinds = [(entry.kind, entry.event) for entry in entries]
    screening, search = LedgerRowKind.SCREENING, LedgerRowKind.SEARCH
    started, finished = TrialLedgerEvent.STARTED, TrialLedgerEvent.FINISHED
    assert kinds == [
        (screening, started),
        (screening, finished),
        (search, started),
        (search, finished),
        (search, started),
        (search, finished),
    ]
    opening, closing, production = entries[0], entries[1], entries[2]
    assert opening.experiment_name == f"screening_{_NAME}"
    # 戦略の名前・探索の計画の要約値・比較の前提（両方の組）は本番の行と同じ値。
    assert opening.strategy_id == production.strategy_id
    assert opening.search_plan_digest == production.search_plan_digest
    assert opening.basis == production.basis
    assert opening.purpose is production.purpose
    assert opening.final_holdout == production.final_holdout
    assert opening.trial_count == production.trial_count and opening.lineage is None
    # 見た区間は最初の選定区間だけで、本番の検証区間とは重ならない（D46 第6.1節）。
    assert opening.validation_intervals == (PERIOD,)
    assert not any(PERIOD.overlaps(item) for item in production.validation_intervals)
    # 識別子は事前スクリーニング専用で、本番の実行番号は 1 から始まる。
    assert opening.experiment_id != production.experiment_id
    assert opening.execution == production.execution == 1
    assert closing.status is ExperimentStatus.COMPLETED
    assert (closing.verdict, closing.results, closing.frequency_class) == (None, None, None)
    assert closing.screening_result is ScreeningLedgerResult.DISPLAY_ONLY
    written = hashlib.sha256((setup.attempt / "screening.json").read_bytes()).hexdigest()
    assert closing.screening_artifact_digest is not None
    assert closing.screening_artifact_digest.hex == written
    assert "試行台帳の実行番号: 1" in setup.screen_output


def test_the_report_and_the_listing_show_the_screening_with_its_result(setup: _Setup) -> None:
    """同じ戦略の先行の実行に出て（決定 D46-Q6）、同じ検証区間を見た数には入らない。"""
    report = (_version(setup.plain) / "report.md").read_text(encoding="utf-8")
    assert "(a) この実行より前に同じ検証区間を見た実行: 0 件、試行の累計 0" in report
    row = next(line for line in report.splitlines() if line.startswith(f"| screening_{_NAME} |"))
    assert row.rstrip(" |").endswith("事前スクリーニング: 表示だけ")
    code, listing = _call(
        [
            "experiment",
            "ledger",
            "--repo-root",
            str(setup.workspace.repo),
            "--out",
            str(setup.plain),
        ]
    )
    # 逆照合 L11 は、別の基点で実行した最新の実行の束縛の記録だけを見る（事前スクリーニングは
    # 対象の外）。
    assert code == 0, listing
    listed = next(
        line for line in listing.splitlines() if line.startswith(f"| screening_{_NAME} |")
    )
    assert "| 事前スクリーニング: 表示だけ | なし | なし |" in listed


@contextmanager
def _ledger_copy(setup: _Setup) -> Iterator[Path]:
    """台帳を変えるテストの後に、作業場の台帳を元のバイトに戻す。"""
    path = setup.workspace.repo / TRIAL_LEDGER_PATH
    before = path.read_bytes()
    try:
        yield path
    finally:
        path.write_bytes(before)
        (setup.workspace.repo / TRIAL_LEDGER_LOCK_PATH).unlink(missing_ok=True)


def test_nothing_runs_when_the_start_line_cannot_be_written(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """決定 D46-Q8: 開始の行を書けなければ事前スクリーニングを始めず、終了コード 1。"""
    monkeypatch.setattr(
        "odyssey_fx.app.screening._run_use_case", lambda *_, **__: pytest.fail("a run started")
    )
    with _ledger_copy(setup) as path:
        before = path.read_bytes()
        (setup.workspace.repo / TRIAL_LEDGER_LOCK_PATH).write_text("left\n", encoding="utf-8")
        code, output = _screen(setup.workspace, setup.experiment, tmp_path / "out")
        assert code == 1 and "LOCKED" in output
        assert path.read_bytes() == before
        assert not (tmp_path / "out").exists()


def test_a_ledger_that_is_not_the_original_is_refused_before_any_run(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D71 §7.6: 宣言が手元で、実行用の worktree でないチェックアウトの台帳には書かない。"""
    monkeypatch.setattr(
        "odyssey_fx.app.screening._run_use_case", lambda *_, **__: pytest.fail("a run started")
    )
    checkout = setup.workspace.repo / ".git"
    checkout.mkdir()
    try:
        with _ledger_copy(setup) as path:
            before = path.read_bytes()
            code, output = _screen(setup.workspace, setup.experiment, tmp_path / "out")
            assert code == 2 and "正本でない" in output
            assert path.read_bytes() == before and not (tmp_path / "out").exists()
    finally:
        checkout.rmdir()


def test_a_missing_finish_line_fails_the_screening_and_a_retry_is_the_next_execution(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """決定 D46-R5: 終わりの行だけ書けなければ終了コード 1。やり直しは 2 つ目の実行番号になる。"""
    monkeypatch.setattr(composition._SearchMinuteBars, "minute_bars", _patched_minute_bars)
    append = fs_store._append_bytes
    calls: list[int] = []

    def fail_the_second(path: Path, keep: int, data: bytes) -> None:
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disconnected")
        append(path, keep, data)

    with _ledger_copy(setup):
        count = len(_ledger_entries(setup.workspace.repo))
        with monkeypatch.context() as patch:
            patch.setattr(fs_store, "_append_bytes", fail_the_second)
            code, output = _screen(setup.workspace, setup.experiment, tmp_path / "first")
        assert code == 1 and "WRITE_FAILED" in output and len(calls) == 2
        left = _ledger_entries(setup.workspace.repo)[count:]
        assert [(item.event, item.execution) for item in left] == [(TrialLedgerEvent.STARTED, 2)]
        code, output = _screen(setup.workspace, setup.experiment, tmp_path / "second")
        assert code == 0, output
        added = _ledger_entries(setup.workspace.repo)[count + 1 :]
        assert [(item.event, item.execution) for item in added] == [
            (TrialLedgerEvent.STARTED, 3),
            (TrialLedgerEvent.FINISHED, 3),
        ]
        assert left[0].experiment_id == added[0].experiment_id


def test_the_candidate_bars_are_never_opened(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """候補の組は目録だけを読み、足は開かない（決定 D46-Q3・D46-P11）。"""
    opened: list[str] = []
    original = composition.open_snapshot_inputs

    def spy(**arguments: Any) -> composition.SnapshotInputs:
        opened.append(str(arguments["snapshot_id"]))
        return original(**arguments)

    monkeypatch.setattr(composition, "open_snapshot_inputs", spy)
    monkeypatch.setattr(composition._SearchMinuteBars, "minute_bars", _patched_minute_bars)
    with _ledger_copy(setup):
        code, output = _screen(setup.workspace, setup.experiment, tmp_path / "out")
        assert code == 0, output
        basis = _ledger_entries(setup.workspace.repo)[-1].basis
    assert opened == [str(basis.standard.snapshot_ref.snapshot_id)]


def test_a_search_experiment_cannot_take_the_screening_name(setup: _Setup, tmp_path: Path) -> None:
    text = setup.experiment.read_text(encoding="utf-8")
    renamed = setup.experiment.with_name("screening_x.yaml")
    renamed.write_text(text.replace(f"id: {_NAME}\n", "id: screening_x\n", 1), encoding="utf-8")
    try:
        code, output = _run(setup.workspace, renamed, tmp_path)
    finally:
        renamed.unlink()
    assert code == 2 and "予約している" in output


def test_an_unreadable_period_is_recorded_as_unavailable(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """結果を出せなくても正常に終わり、台帳には「出せない」と書く（決定 D46-R2）。"""
    monkeypatch.setattr(
        composition._SearchMinuteBars,
        "minute_bars",
        lambda *_: MinuteBarsUnavailable(reason="artificial"),
    )
    with _ledger_copy(setup):
        code, output = _screen(setup.workspace, setup.experiment, tmp_path / "out")
        assert code == 0, output
        closing = _ledger_entries(setup.workspace.repo)[-1]
    data = json.loads((tmp_path / "out/screening.json").read_text(encoding="utf-8"))
    assert data["status"] == "UNAVAILABLE"
    assert closing.event is TrialLedgerEvent.FINISHED
    assert closing.screening_result is ScreeningLedgerResult.UNAVAILABLE


def test_no_row_is_written_when_no_trial_compiles(
    setup: _Setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """組み立てられた試行が 0 件なら、run をせず区間を見ないので行を書かない。"""
    from odyssey_fx.app import screening

    original = composition._prepare_trial

    def rejected(**arguments: Any) -> Any:
        prepared = original(**arguments)
        plan = replace(
            prepared.plan,
            compiled_ref=None,
            compile_rejections=("ARTIFICIAL",),
            expected_config_digests=(),
        )
        return replace(prepared, plan=plan, compiled=None, run_configs=(), expected_run_ids=())

    monkeypatch.setattr(screening, "_prepare_trial", rejected)
    monkeypatch.setattr(screening, "_run_use_case", lambda *_, **__: pytest.fail("a run started"))
    with _ledger_copy(setup) as path:
        before = path.read_bytes()
        code, output = _screen(setup.workspace, setup.experiment, tmp_path / "out")
        assert code == 0, output
        assert path.read_bytes() == before
    assert "試行台帳の実行番号" not in output
    data = json.loads((tmp_path / "out/screening.json").read_text(encoding="utf-8"))
    assert data["status"] == "UNAVAILABLE" and data["rejected_trials"] == [0]


def test_a_lineage_may_name_a_search_row_but_not_a_screening_row(
    setup: _Setup, tmp_path: Path
) -> None:
    """元の実行に事前スクリーニングの行を書いた設定は、始める前に断る（決定 D46-T1）。
    本番の行なら通る。"""
    entries = _ledger_entries(setup.workspace.repo)
    screening = next(item for item in entries if item.kind is LedgerRowKind.SCREENING)
    production = next(item for item in entries if item.kind is LedgerRowKind.SEARCH)

    def run(origin: TrialLedgerEntryV6, name: str) -> tuple[int, str]:
        text = setup.experiment.read_text(encoding="utf-8")
        text = text.replace(f"id: {_NAME}\n", f"id: {name}\n", 1) + (
            "lineage:\n"
            f"  derived_from: {{experiment_id: {origin.experiment_id}, execution: 1}}\n"
            "  change_kinds: [PARAMETERS]\n"
            '  note: "artificial"\n'
        )
        path = setup.experiment.with_name(f"{name}.yaml")
        path.write_text(text, encoding="utf-8")
        try:
            return _run(setup.workspace, path, tmp_path)
        finally:
            path.unlink()

    with _ledger_copy(setup) as ledger:
        before = ledger.read_bytes()
        code, output = run(screening, "from_a_screening")
        assert code == 2 and "事前スクリーニングの行である" in output, output
        assert ledger.read_bytes() == before
        assert not (tmp_path / "runs/experiments/from_a_screening/v1/search").exists()
        assert not list(tmp_path.rglob("experiment_manifest.json"))
        code, output = run(production, "from_a_search")
        assert code == 0, output
        written = _ledger_entries(setup.workspace.repo)[-1].lineage
    assert written is not None and written.derived_from is not None
    assert written.derived_from.experiment_id == production.experiment_id
    assert written.viewed_before == production.validation_intervals
