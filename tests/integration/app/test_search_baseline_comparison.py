"""基準との比べの成果物と表示の結合テスト（人工データ。D45 §5.2・§5.3・§7.1・§10、実装 A-3）。

T02 の人工データの作業場（足の 4 本値は取引が起きる人工の価格表 `trending_bars`。取引の診断の結合
テストと同じ）に候補の組の snapshot と人工の基準の定義
（`configs/baselines/breakout_both_h1_v1.yaml`。**テスト用の定義で、宣言のパスは読まない**）を
置き、テスト用の研究ポリシー版 3（2 fold。**テスト用であり研究ポリシーではない**）を指す探索の
実験を 1 試行で実行する。

1. 基準の実験が無い成果物の保存先でカードの実験を実行する → 組ごとの成果物は「基準がまだ無い」
   （表 2-B の B0 × F5）で、鍵（通貨・研究ポリシーの版・snapshot の組・定義の版）と基準の実験の
   識別子を持つ。結末記録はそのダイジェストを持つ。
2. 同じ鍵の基準の実験（識別子は 1 の鍵のもの。**テストではカードと同じ戦略・同じ格子**）を実行して
   から、同じ保存先でカードの実験を実行する → 「比べた」（B2）。カードと基準が同じ戦略なので、両方に
   値のある項目の差はすべて 0、日ごとの損益の相関は 1（ばらつきがあれば）、両方に建玉のある日は
   カードが建玉を持った日と同じ数。
3. 先読みを持ち込まないことの検査（D45 §10）: 基準があってもなくても、カードの選定・判定・run の
   識別子・結果のダイジェストは同じ（比べは判定の入力にならない）。
4. レポートの順 9 に小見出し「基準との比べ（判定に使わない）」が取引の診断の後に出て、判定の節
   （順 1〜8）には出ない。基準の実験そのもののレポートは「基準そのもの」と書く。
5. 事前登録の時点の基準の定義（実験設定の `baseline_definition`。実装 A-3b）を書かない実験は、定義が
   ある作業場では比べを作らず「出せない（事前登録の記録に版が無い）」になり、鍵の行は「基準の定義の版が
   事前登録の記録に無い」（決定 A3b-2 = B・仮置き 9 = B）。書いた実験と run の識別子・結果の
   ダイジェスト・選定・判定は同じ（D45 §10 の先読みを持ち込まないことの検査）。
6. Mac で実行するカードの流れ（D45 第18節）: 基準の版のディレクトリと `baseline_path_run_ids` の
   経路の run だけを使い捨ての写しに置き、`experiment run --baseline-root` で渡すと「比べた」。
   経路の run を写さなければ「出せない」（カードは止まらない）。

人工データだけを使う（成績の値は確かめない。差が 0 であること・件数・構造だけを見る）。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, fields, replace
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app import baseline_source
from odyssey_fx.common.errors import KernelValueError
from odyssey_fx.evaluation.adapters.fs_store import (
    read_baseline_comparison,
    read_experiment_outcome,
    read_unit_records,
    run_directory,
)
from odyssey_fx.evaluation.domain.baseline_comparison import (
    COMPARED_METRICS,
    NO_RECORDED_VERSION,
    BaselineComparisonReport,
    BaselineState,
    baseline_comparison_digest,
)
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from tests.fixtures.acceptance import t02_workspace
from tests.fixtures.acceptance.t02_run import raw_bars
from tests.fixtures.acceptance.t02_workspace import T02Workspace, accept_candidate, build_workspace
from tests.fixtures.evaluation.search_experiments import (
    _call,
    _run,
    install_policy_v3,
    write_search_experiment,
)
from tests.integration.app.test_search_artifact_identity_trending import trending_bars

ONE_TRIAL: Final = (
    "    - {instance: m15_ema, parameter: period, values: [10]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10]}"
)
_SYMBOLS: Final = ("USDJPY", "EURJPY", "GBPJPY", "AUDJPY", "EURUSD", "GBPUSD", "AUDUSD", "USDCHF")
#: テスト用の基準の定義（人工。宣言のパスは比べでは読まない）。
_DEFINITION: Final = (
    'schema_version: 1\ndefinition: "breakout_both_h1"\ndefinition_version: 1\ntimeframe: "1h"\n'
    "strategies:\n"
    + "".join(f'  {symbol}: "configs/strategies/x_{symbol.lower()}.yaml"\n' for symbol in _SYMBOLS)
    + 'grid:\n  axes:\n    - {instance: "channel", parameter: "lookback", values: [24]}\n'
)


@dataclass(frozen=True)
class _Setup:
    workspace: T02Workspace
    without: Path
    with_baseline: Path
    baseline_name: str
    candidate: str
    codes: tuple[int, ...]
    output: str


#: 事前登録の時点の基準の定義（カードの事前登録の生成が書く項目。D45 §5.2、実装 A-3b）。
_RECORDED: Final = (
    'baseline_definition:\n  definition: "breakout_both_h1"\n  definition_version: 1\n'
)


def _write(workspace: T02Workspace, name: str, candidate: str, *, recorded: bool = True) -> Path:
    """探索の実験設定を書く。カードの実験は事前登録の時点の定義の版を持つ（`recorded`）。基準の
    実験そのものは持たない（基準の事前登録の生成は書かない）。"""
    path = write_search_experiment(
        workspace.repo,
        f"{name}.yaml",
        experiment_id=name,
        policy_version=3,
        axes=ONE_TRIAL,
        max_trials=1,
        candidate_snapshot=candidate,
    )
    if recorded:
        path.write_text(path.read_text(encoding="utf-8") + _RECORDED, encoding="utf-8")
    return path


def _version(out: Path, name: str) -> Path:
    return out / f"runs/experiments/{name}/v1"


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory) -> _Setup:
    root = tmp_path_factory.mktemp("search-baseline-comparison")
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
    definition = workspace.repo / "configs/baselines/breakout_both_h1_v1.yaml"
    definition.parent.mkdir(parents=True, exist_ok=True)
    definition.write_text(_DEFINITION, encoding="utf-8")
    without = root / "without"
    code_a, out_a = _run(workspace, _write(workspace, "card_before", candidate), without)
    first = read_baseline_comparison(_version(without, "card_before"), Variant.STANDARD)
    assert first is not None and first.key.experiment_name is not None, out_a
    name = first.key.experiment_name
    with_baseline = root / "with_baseline"
    code_b, out_b = _run(
        workspace, _write(workspace, name, candidate, recorded=False), with_baseline
    )
    code_c, out_c = _run(workspace, _write(workspace, "card_after", candidate), with_baseline)
    return _Setup(
        workspace=workspace,
        without=without,
        with_baseline=with_baseline,
        baseline_name=name,
        candidate=candidate,
        codes=(code_a, code_b, code_c),
        output=out_a + out_b + out_c,
    )


def _report(out: Path, name: str, variant: Variant) -> BaselineComparisonReport:
    report = read_baseline_comparison(_version(out, name), variant)
    assert report is not None
    return report


def test_all_runs_finish(setup: _Setup) -> None:
    assert setup.codes == (0, 0, 0), setup.output


def test_without_the_baseline_the_card_says_there_is_no_baseline_yet(setup: _Setup) -> None:
    directory = _version(setup.without, "card_before")
    outcome = read_experiment_outcome(directory)
    assert outcome is not None
    assert [item.variant for item in outcome.baseline_comparison] == list(VARIANTS)
    for item in outcome.baseline_comparison:
        report = _report(setup.without, "card_before", item.variant)
        assert baseline_comparison_digest(report) == item.digest
        assert report.state is BaselineState.NO_BASELINE
        assert report.key.definition == "breakout_both_h1" and report.key.definition_version == 1
        assert report.key.research_policy_version == 3
        assert report.path == () and report.daily is None
    saved = json.loads((directory / "experiment_outcome.json").read_text(encoding="utf-8"))
    assert set(saved["baseline_comparison"][0]) == {"variant", "digest"}


def test_the_baseline_experiment_itself_has_no_comparison(setup: _Setup) -> None:
    directory = _version(setup.with_baseline, setup.baseline_name)
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.baseline_comparison == ()
    assert read_baseline_comparison(directory, Variant.STANDARD) is None
    saved = json.loads((directory / "experiment_outcome.json").read_text(encoding="utf-8"))
    assert "baseline_comparison" not in saved
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert text.count("この実験は比較の基準そのものなので、基準との比べは出さない") == 2


def test_with_the_same_strategy_as_baseline_every_difference_is_zero(setup: _Setup) -> None:
    for variant in VARIANTS:
        report = _report(setup.with_baseline, "card_after", variant)
        assert report.state is BaselineState.COMPARED, report.detail
        assert report.key.experiment_name == setup.baseline_name
        assert isinstance(report.baseline_git_commit, str)  # テストの作業場は git の外なので空
        assert [item.metric for item in report.path] == list(COMPARED_METRICS)
        values = [item for item in report.path if item.difference is not None]
        values += [
            item for fold in report.folds for item in fold.values if item.difference is not None
        ]
        assert values, "両方に値のある項目が 1 つも無い"
        assert all(item.difference == 0 for item in values)
        assert all(item.card == item.baseline for item in values)
        daily = report.daily
        assert daily is not None and daily.common_days > 0
        assert daily.both_held_days > 0
        assert daily.overlap_ratio == Decimal(daily.both_held_days) / Decimal(daily.common_days)
        if daily.correlation is not None:
            assert abs(daily.correlation - 1) < Decimal("1e-20")


def test_the_comparison_does_not_change_the_judgement_or_the_runs(setup: _Setup) -> None:
    """先読みを持ち込まないことの検査（D45 §10）: 基準の有無で判定・選定・run が同じ。"""
    before = read_experiment_outcome(_version(setup.without, "card_before"))
    after = read_experiment_outcome(_version(setup.with_baseline, "card_after"))
    assert before is not None and after is not None
    assert before.search is not None and after.search is not None
    assert before.status is after.status
    for variant in VARIANTS:
        one, two = (
            dict(before.search.variants.items())[variant],
            dict(after.search.variants.items())[variant],
        )
        for item in fields(one):
            if item.name != "path":
                assert getattr(one, item.name) == getattr(two, item.name), (variant, item.name)
        # 経路の区間の run は、基準の実験が先に同じ設定で実行した run を再利用する（テストでは
        # カードと
        # 基準が同じ戦略のため。D07 §19.6）。再利用の印のほかは同じ。
        assert [replace(row, run_reused=None) for row in one.path.segments] == [
            replace(row, run_reused=None) for row in two.path.segments
        ]
        assert (one.path.end, one.path.metrics, one.path.trade_count, one.path.final_balance) == (
            two.path.end,
            two.path.metrics,
            two.path.trade_count,
            two.path.final_balance,
        )
    assert before.search.combined == after.search.combined
    for variant in VARIANTS:
        _, runs_before = read_unit_records(_version(setup.without, "card_before"), variant)
        _, runs_after = read_unit_records(_version(setup.with_baseline, "card_after"), variant)
        assert {key: (r.run_id, r.result_digest) for key, r in runs_before.items()} == {
            key: (r.run_id, r.result_digest) for key, r in runs_after.items()
        }


def test_the_report_shows_the_comparison_only_in_the_diagnosis(setup: _Setup) -> None:
    text = (_version(setup.with_baseline, "card_after") / "report.md").read_text(encoding="utf-8")
    judged, diagnosis = text.split("## 9. 診断（判定に使わない）")
    assert "基準との比べ" not in judged
    assert diagnosis.count("#### 基準との比べ（判定に使わない）") == 2
    assert diagnosis.count("経路の差（この版 − 基準）") == 2
    assert diagnosis.count("日ごとの損益の相関と、両方に建玉のある日の割合") == 2
    assert diagnosis.count("基準を作ったコードの版") == 2
    assert diagnosis.count("似すぎの印を付ける線は置かず") == 2
    for section in diagnosis.split("#### 基準との比べ（判定に使わない）")[1:]:
        assert section.index("経路の差") > 0
    # 取引の診断の後、局面の前（版 3 の実験に局面は無い）に置く。
    assert diagnosis.index("#### 取引の診断（判定に使わない）") < diagnosis.index(
        "#### 基準との比べ（判定に使わない）"
    )
    before = (_version(setup.without, "card_before") / "report.md").read_text(encoding="utf-8")
    expected = "基準がまだ無い: この実験の成果物の置き場に、鍵の一致する基準の実験が無い"
    assert before.count(expected) == 2


def test_a_comparison_that_cannot_be_made_does_not_stop_the_card(
    setup: _Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """比べを組み立てられなくても、カードの実行・判定・結末記録は止まらない（仮置き 15 の決定）。

    基準を探す口が構造エラーを出す人工の故障を入れる。成果物は「出せない（理由）」になる。
    """

    def broken(self: object, variant: Variant) -> object:
        raise KernelValueError("an artificial failure of the baseline lookup")

    monkeypatch.setattr(baseline_source.FileSystemBaselineSource, "lookup", broken)
    experiment = _write(setup.workspace, "card_broken", setup.candidate)
    code, output = _run(setup.workspace, experiment, setup.with_baseline)
    assert code == 0, output
    outcome = read_experiment_outcome(_version(setup.with_baseline, "card_broken"))
    assert outcome is not None and outcome.search is not None
    for variant in VARIANTS:
        report = _report(setup.with_baseline, "card_broken", variant)
        assert report.state is BaselineState.UNAVAILABLE
        assert report.detail is not None and "組み立てられない" in report.detail


def test_an_experiment_without_the_recorded_version_is_not_compared(
    setup: _Setup, tmp_path: Path
) -> None:
    """定義がある作業場で、事前登録の記録に版が無い実験は比べを作らない（決定 A3b-2 = B・仮置き 9 =
    B）。項目のある実験（`card_before`）と、run の識別子・結果のダイジェスト・選定・判定は同じ。"""
    experiment = _write(setup.workspace, "card_unrecorded", setup.candidate, recorded=False)
    out = tmp_path / "unrecorded"
    code, output = _run(setup.workspace, experiment, out)
    assert code == 0, output
    before = read_experiment_outcome(_version(setup.without, "card_before"))
    unrecorded = read_experiment_outcome(_version(out, "card_unrecorded"))
    assert before is not None and unrecorded is not None
    assert before.search is not None and unrecorded.search is not None
    assert before.status is unrecorded.status
    assert before.search.combined == unrecorded.search.combined
    for variant in VARIANTS:
        one, two = (
            dict(before.search.variants.items())[variant],
            dict(unrecorded.search.variants.items())[variant],
        )
        for item in fields(one):
            if item.name != "path":
                assert getattr(one, item.name) == getattr(two, item.name), (variant, item.name)
        assert (one.path.end, one.path.metrics, one.path.trade_count, one.path.final_balance) == (
            two.path.end,
            two.path.metrics,
            two.path.trade_count,
            two.path.final_balance,
        )
        _, runs_before = read_unit_records(_version(setup.without, "card_before"), variant)
        _, runs_unrecorded = read_unit_records(_version(out, "card_unrecorded"), variant)
        assert {key: (r.run_id, r.result_digest) for key, r in runs_before.items()} == {
            key: (r.run_id, r.result_digest) for key, r in runs_unrecorded.items()
        }
        report = _report(out, "card_unrecorded", variant)
        assert report.state is BaselineState.UNAVAILABLE
        assert report.detail == NO_RECORDED_VERSION
        assert report.key.definition is None and report.key.experiment_name is None
        assert report.path == () and report.daily is None
    text = (_version(out, "card_unrecorded") / "report.md").read_text(encoding="utf-8")
    assert (
        text.count("基準の定義の版が事前登録の記録に無い（鍵が完全に一致する基準とだけ比べる") == 2
    )
    assert text.count("基準との比べを出せない: 事前登録の記録に版が無い（判定は変わらない）") == 2
    assert "基準の定義が無い（鍵が" not in text


def _run_with_baseline_root(
    workspace: T02Workspace, experiment: Path, out: Path, baseline_root: Path
) -> tuple[int, str]:
    return _call(
        [
            "experiment",
            "run",
            "--experiment",
            str(experiment),
            "--snapshots",
            str(workspace.repo / "data/snapshots"),
            "--out",
            str(out),
            "--repo-root",
            str(workspace.repo),
            "--baseline-root",
            str(baseline_root),
        ]
    )


def test_the_path_run_ids_are_the_runs_of_the_baseline_path(setup: _Setup) -> None:
    """`baseline_path_run_ids` は両組の経路の試行のある区間の run を重複なく昇順で返す。

    D45 第18節。
    """
    directory = _version(setup.with_baseline, setup.baseline_name)
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    expected = {
        str(row.run_id)
        for variant in VARIANTS
        for row in dict(outcome.search.variants.items())[variant].path.segments
        if row.trial_index is not None
    }
    found = baseline_source.baseline_path_run_ids(directory)
    assert found and found == tuple(sorted(expected))
    assert all(run_directory(setup.with_baseline, run).is_dir() for run in found)
    # 基準の版のディレクトリの無い保存先では結末記録も無いので空。
    assert baseline_source.baseline_path_run_ids(_version(setup.without, setup.baseline_name)) == ()


def test_a_card_compares_against_a_disposable_copy_of_the_baseline(
    setup: _Setup, tmp_path: Path
) -> None:
    """Mac で実行するカードの流れ（D45 第18節）: 別の保存先で実行した基準の版のディレクトリと経路の
    run
    だけを使い捨ての写しに置き、`--baseline-root` で渡すと「比べた」。写しに経路の run が無ければ
    「出せない」（カードは止まらない）。"""
    source = _version(setup.with_baseline, setup.baseline_name)
    copy = tmp_path / "baseline_copy"
    shutil.copytree(source, _version(copy, setup.baseline_name))
    for run in baseline_source.baseline_path_run_ids(source):
        shutil.copytree(run_directory(setup.with_baseline, run), run_directory(copy, run))
    experiment = _write(setup.workspace, "card_mac", setup.candidate)
    code, output = _run_with_baseline_root(setup.workspace, experiment, tmp_path / "out", copy)
    assert code == 0, output
    for variant in VARIANTS:
        report = _report(tmp_path / "out", "card_mac", variant)
        assert report.state is BaselineState.COMPARED, report.detail
        assert report.key.experiment_name == setup.baseline_name
    # 版のディレクトリだけで経路の run を写さなかった写し → 出せない（理由）。
    bare = tmp_path / "bare_copy"
    shutil.copytree(source, _version(bare, setup.baseline_name))
    code, output = _run_with_baseline_root(setup.workspace, experiment, tmp_path / "out_bare", bare)
    assert code == 0, output
    for variant in VARIANTS:
        report = _report(tmp_path / "out_bare", "card_mac", variant)
        assert report.state is BaselineState.UNAVAILABLE
