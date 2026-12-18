"""前さばきのコマンド `experiment screen` の結合テスト（人工データ。D46 の実装 PR 2）。

T02 の人工データの作業場（足の 4 本値は取引が起きる人工の価格表 `trending_bars`。取引の診断の
結合テストと同じ）で、試験用の研究ポリシー版 3（2 fold。**テスト用であり研究ポリシーではない**）を
指す 1 試行の探索の実験に、前さばきを当てる。T02 の snapshot には 1 分足の系列が無いので、1 分足の
読み口だけを「15 分足を読んで 1 分ごとに同じ 4 本値の足に分けたもの」に差し替える（人工。読みの
制限は本物の読み口を通る）。1 時間足は snapshot の 1 時間足をそのまま読む。

確かめること:

- 成果物 `screening.json`・`screening.md` が書かれ、合図の数が判断履歴の注文の要求の数と一致する
  （D46 §11 の PR 2 の試験）。前さばきの run は探索の実験の同じ単位（標準の組・最初の選定区間・
  試行 0）と同じ識別子になる。
- 判断履歴の作業場は消え、成果物の置き場には 2 つのファイルだけが残る。`runs/<run_id>/` は作らない
  （§11.1 の S-7）。
- 先読みの確かめの 3: 1 分足と 1 時間足の読み口へは、前さばきの期間（最初の選定区間）だけを
  要求する。
- 先読みの確かめの 4: 前さばきの成果物を版の置き場に置いてから探索の実験を走らせても、全単位の
  run の識別子と結果のダイジェスト・判定が、前さばきの無い実行と同じ。
- 同じ置き場に 2 回目を走らせると、何も書かずに拒否する。

人工データだけを使う（実価格・成績の値は確かめない。件数・識別子・構造だけを見る）。
"""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import main
from odyssey_fx.common.time import Interval, UtcTime
from odyssey_fx.evaluation.adapters.fs_store import (
    FileSystemResultRepository,
    read_experiment_outcome,
    read_unit_records,
)
from odyssey_fx.evaluation.application.ports import MinuteBars, MinuteBarsUnavailable
from odyssey_fx.evaluation.application.screening_stage import entry_signals
from odyssey_fx.evaluation.domain.search import TrialPhase, TrialUnitKey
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
#: 試験用の 2 fold の最初の選定区間（fold 0 の選定区間。どの検証区間にも入らない）。
PERIOD: Final = Interval(
    UtcTime.parse("2015-01-04T22:00:00Z"), UtcTime.parse("2015-01-08T22:00:00Z")
)
_ONE_MINUTE: Final = timedelta(minutes=1)
_REAL_MINUTE_BARS: Final = composition._SearchMinuteBars.minute_bars
#: 前さばきの読み口への要求（時間足の名前・組・bounds・window）。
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
    install_policy_v3(workspace.repo)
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
    # 実行器の置き場（版の置き場の screening/attempts/<試み>/）に前さばきの成果物を先に置く。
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
    assert text.startswith("# 前さばき（判定に使わない）")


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
    # 前さばきの run は探索の実験の同じ単位と同じ設定なので、同じ識別子になる。
    assert trial["run_id"] == str(record.run_id)
    assert trial["entry_request_count"] == len(signals) > 0
    assert trial["signal_count"] + trial["outside_period_count"] == len(signals)


def test_the_screening_leaves_no_run_directory(setup: _Setup) -> None:
    # 版の置き場の下には前さばきの置き場だけがあり、runs/<run_id>/ も作業場も残らない。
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
