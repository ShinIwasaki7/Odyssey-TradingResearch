"""研究ポリシー第 6 版の実験を採用審査の規則 版 3 で審査する経路と run の画面（D34 §5.4・§7・
§12 の PV6-11・PV6-12・PV6-14。実装 PR 6-2）。

作業場は `test_policy_v6_swap_entry.py` と同じ（T02 の作業場・試験用の第 5 版の形と第 6 版の形・
人工の値の版。`build_setup`）。審査の規則 版 3 は**この試験の作業場の中だけ**に、版管理の版 2 の
写しで行 3 だけを `FITS_WHEN_MODELED` にしたファイルと登録簿の 1 行で置く（効き始めの行を作業場の
人工の試行台帳に合わせるため。値は登録の PR 6-3 で版管理に足した版 3 と同じ）。

確かめること（数値は読まない。終了コード・審査台帳の行の項目・数値の記録の行 3 の項目だけ）:

- PV6-11・PV6-12（結合の経路）: 計上する探索の実験の実行を、版 3 の登録より後に開始した実行として
  審査すると、行 3 は両組とも `FITS` で、行に計上の有無・値の版の識別子・仮定付きの付与の件数の
  合計の 3 項目が入る（審査台帳を読み直しても同じ。数値の記録の行 3 にも同じ 3 項目）。
- 同じ実験の、版 3 の登録より前に開始した実行には版 1 が当たり、計上した run でも行 3 は今までの
  規則（日をまたいだ取引）で決まり、行に 3 項目は入らない（版 1・版 2 の行の形は変わらない）。
- PV6-14: `run` の画面の「swap / rollover の計上」の行は、計上した run で値の版の識別子を 64 桁の
  まま出し、計上しない run は今と同じ「なし（ADR-0029）」。

人工データの判定は「満たす」にならないので、試行台帳の結末の行の判定だけを人工の
`MEETS_STANDARD` にする（`test_experiment_review_conversion.py` の `_promote` と同じ）。全体の
結果（進める・進めない）は人工データの性質で決まるので確かめない。
"""

from __future__ import annotations

import io
import json
import shutil
from collections.abc import Iterator, Sequence
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config.adoption_review import load_adoption_review_rules
from odyssey_fx.common.ids import ExperimentId
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_PATH,
    ledger_line_bytes,
    read_trial_ledger_file,
)
from odyssey_fx.evaluation.adapters.review_store import (
    ADOPTION_REVIEW_LEDGER_PATH,
    ADOPTION_REVIEW_LOCK_PATH,
    REVIEW_DIRECTORY,
    REVIEW_RECORD_FILE,
    ReviewLedgerContents,
    read_review_ledger_file,
)
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.domain.adoption_review import (
    AdoptionReviewEntry,
    CostFitRow,
    CostModelRow,
    FitOutcome,
    SwapModeledFitRow,
    SwapRule,
)
from odyssey_fx.evaluation.domain.search import (
    EvidenceAxis,
    LedgerResults,
    ProfitabilityAxis,
    SearchVerdict,
    TrialLedgerEvent,
    TrialLedgerLine,
)
from odyssey_fx.evaluation.domain.variant import VARIANTS
from tests.fixtures.evaluation.adoption_review import REPO_ROOT, install_version_1_rules
from tests.integration.app.test_policy_v6_swap_entry import (
    _run_single,
    _search,
    _Setup,
    _single,
    build_setup,
)

_RULES: Final = Path("configs/policies/adoption_review")
_NAME: Final = "swap_review"
_SWAP_V2: Final = "swap_rollover: {rule: ANY_CROSSING}"


@dataclass(frozen=True, slots=True)
class _Env:
    setup: _Setup
    #: 実行ごとの成果物の根（記録票の束縛はその実行を指す。CT-19 と同じく実行 1 の根を写して
    #: 実行 2 を走らせる）。
    outs: dict[int, Path]
    experiment_id: ExperimentId
    ledger: bytes


def _cli(args: Sequence[str]) -> tuple[int, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(list(args))
    return code, stdout.getvalue() + stderr.getvalue()


def _trial_lines(repo: Path) -> tuple[TrialLedgerLine, ...]:
    contents = read_trial_ledger_file(repo / TRIAL_LEDGER_PATH)
    assert isinstance(contents, TrialLedgerContents), contents
    return contents.lines


def _promote(repo: Path, experiment_id: ExperimentId, execution: int) -> None:
    """その実行の結末の行（台帳の最後の行）の判定を人工の `MEETS_STANDARD` にする。"""
    lines = list(_trial_lines(repo))
    last = lines[-1].entry
    assert (last.experiment_id, last.execution, last.event) == (
        experiment_id,
        execution,
        TrialLedgerEvent.FINISHED,
    )
    assert last.results is not None
    variants = last.results.variants.map(
        lambda _, item: replace(
            item,
            verdict=SearchVerdict.MEETS_STANDARD,
            frequency_class="ALL",
            profitability=ProfitabilityAxis.MET,
            evidence=EvidenceAxis.SUFFICIENT,
            hold=None,
        )
    )
    entry = replace(
        last,
        verdict=SearchVerdict.MEETS_STANDARD,
        results=LedgerResults(split=False, hold=None, variants=variants),
    )
    lines[-1] = TrialLedgerLine.of(entry, lines[-1].prev)
    (repo / TRIAL_LEDGER_PATH).write_bytes(b"".join(ledger_line_bytes(line) for line in lines))


def _run_search(setup: _Setup, experiment: Path, out: Path) -> None:
    code, output = _cli(
        [
            "experiment",
            "run",
            "--experiment",
            str(experiment),
            "--snapshots",
            str(setup.snapshots),
            "--out",
            str(out),
            "--repo-root",
            str(setup.repo),
        ]
    )
    assert code == 0, output


def _register_v3(repo: Path) -> None:
    """試験の作業場の中だけに、規則の版 3（版 2 の写しで行 3 だけ `FITS_WHEN_MODELED`）を、人工の
    試行台帳の今の末尾の行の後から効く版として登録する（版 2 は登録しない。版 1 の次が版 3）。"""
    text = (REPO_ROOT / _RULES / "adoption_review_v2.yaml").read_text(encoding="utf-8")
    assert text.count("\nversion: 2\n") == 1 and text.count(_SWAP_V2) == 1
    text = text.replace("\nversion: 2\n", "\nversion: 3\n").replace(
        _SWAP_V2, "swap_rollover: {rule: FITS_WHEN_MODELED}"
    )
    path = repo / _RULES / "adoption_review_v3.yaml"
    path.write_text(text, encoding="utf-8")
    rules, rules_digest = load_adoption_review_rules(path, version=3)
    assert rules.swap_rule is SwapRule.FITS_WHEN_MODELED
    tail = _trial_lines(repo)[-1].digest.hex
    registry = repo / _RULES / "registry.yaml"
    registry.write_text(
        registry.read_text(encoding="utf-8")
        + f'  - {{id: adoption_review, version: 3, digest: "{rules_digest.hex}",'
        f' effective_after: "{tail}"}}\n',
        encoding="utf-8",
    )


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> _Env:
    """計上する探索の実験を 2 回走らせる。1 回目の後に版 3 を登録するので、実行 1 には版 1、
    実行 2 には版 3 が当たる（R1-10 (a)。CT-19 と同じ当て方）。"""
    setup = build_setup(tmp_path_factory.mktemp("policy-v6-review"))
    install_version_1_rules(setup.repo)
    experiment = _search(setup, _NAME)
    first = tmp_path_factory.mktemp("policy-v6-review-out")
    _run_search(setup, experiment, first)
    target = _trial_lines(setup.repo)[-1].entry.experiment_id
    _promote(setup.repo, target, 1)
    _register_v3(setup.repo)
    second = tmp_path_factory.mktemp("policy-v6-review-out2") / "out"
    shutil.copytree(first, second, symlinks=True)
    _run_search(setup, experiment, second)
    _promote(setup.repo, target, 2)
    return _Env(
        setup=setup,
        outs={1: first, 2: second},
        experiment_id=target,
        ledger=(setup.repo / TRIAL_LEDGER_PATH).read_bytes(),
    )


@pytest.fixture(autouse=True)
def restore(request: pytest.FixtureRequest) -> Iterator[None]:
    """審査の試験は同じ出発点（判定を書き換えた試行台帳・空の審査台帳）から始める。"""
    if "env" not in request.fixturenames:
        yield
        return
    env = request.getfixturevalue("env")
    assert isinstance(env, _Env)
    repo = env.setup.repo
    (repo / TRIAL_LEDGER_PATH).write_bytes(env.ledger)
    (repo / ADOPTION_REVIEW_LEDGER_PATH).write_bytes(b"")
    (repo / ADOPTION_REVIEW_LOCK_PATH).unlink(missing_ok=True)
    yield
    (repo / ADOPTION_REVIEW_LOCK_PATH).unlink(missing_ok=True)


def _review(env: _Env, execution: int) -> AdoptionReviewEntry:
    out = env.outs[execution]
    code, output = _cli(
        [
            "experiment",
            "review",
            "--experiment-id",
            str(env.experiment_id),
            "--execution",
            str(execution),
            "--repo-root",
            str(env.setup.repo),
            "--experiment-dir",
            str(out / f"runs/experiments/{_NAME}/v1"),
            "--snapshots",
            str(env.setup.snapshots),
            "--out",
            str(out),
        ]
    )
    assert code in (0, 7, 8), output  # 進める・進めない・保留（どれも審査台帳に行を残す）
    contents = read_review_ledger_file(env.setup.repo / ADOPTION_REVIEW_LEDGER_PATH)
    assert isinstance(contents, ReviewLedgerContents), contents
    (line,) = contents.lines
    assert line.entry.execution == execution
    return line.entry


def _swap_row(rows: tuple[CostFitRow, ...]) -> CostFitRow:
    (found,) = [row for row in rows if row.row is CostModelRow.SWAP_ROLLOVER]
    return found


def _record_rows(env: _Env, entry: AdoptionReviewEntry) -> dict[str, list[dict[str, object]]]:
    """数値の記録（版管理の外）の組ごとの適合の検査の行（行 3 の項目だけを見る）。"""
    path = (
        env.outs[entry.execution]
        / f"runs/experiments/{_NAME}/v1"
        / REVIEW_DIRECTORY
        / entry.review_nonce
        / REVIEW_RECORD_FILE
    )
    record = json.loads(path.read_text(encoding="utf-8"))
    return {
        variant.value: record["variants"][variant.value]["cost_model_fit"]["rows"]
        for variant in VARIANTS
    }


def test_pv6_11_12_version_3_fits_a_modeled_search_and_records_the_swap_facts(env: _Env) -> None:
    entry = _review(env, 2)
    assert entry.review_rules_ref.version == 3
    for _, rows in entry.cost_model_fit.items():
        row = _swap_row(rows)
        assert isinstance(row, SwapModeledFitRow), row
        assert row.outcome is FitOutcome.FITS and row.capabilities == ()
        assert row.swap_modeled is True
        assert row.swap_table_version_id == env.setup.ref.version_id
        # 人工の値の版は仮定付きの行を持たない（`write_swap_version`）ので合計は 0。
        assert row.swap_assumed_total == 0
    for recorded in _record_rows(env, entry).values():
        (row3,) = [item for item in recorded if item["row"] == "SWAP_ROLLOVER"]
        assert row3["outcome"] == "FITS"
        assert row3["swap_modeled"] is True
        assert row3["swap_table_version_id"] == env.setup.ref.version_id
        assert row3["swap_assumed_total"] == 0
        others = [item for item in recorded if item["row"] != "SWAP_ROLLOVER"]
        assert all(set(item) == {"row", "outcome", "capabilities"} for item in others)


def test_pv6_12_version_1_keeps_the_row_shape_for_a_modeled_search(env: _Env) -> None:
    """版 3 の登録より前に開始した実行には版 1 が当たる。計上した run でも行 3 は今までの規則で
    決まり、行に 3 項目を足さない（版 1・版 2 の行の形とダイジェストは変わらない）。"""
    entry = _review(env, 1)
    assert entry.review_rules_ref.version == 1
    for _, rows in entry.cost_model_fit.items():
        row = _swap_row(rows)
        assert type(row) is CostFitRow
        assert row.outcome is not FitOutcome.UNDETERMINED  # 固定した試行の再実行は完走した
    for recorded in _record_rows(env, entry).values():
        assert all(set(item) == {"row", "outcome", "capabilities"} for item in recorded)


def test_pv6_14_the_run_screen_shows_the_whole_swap_version_id(env: _Env, tmp_path: Path) -> None:
    setup = env.setup
    code, output = _run_single(setup, _single(setup, "screen_swap", swap=True), tmp_path / "a")
    assert code == 0, output
    version_id = setup.ref.version_id
    assert len(version_id) == 64
    assert f"swap / rollover の計上: あり（値の版 {version_id}、仮定付きの付与 0 件）" in output
    code, output = _run_single(setup, _single(setup, "screen_plain", swap=False), tmp_path / "b")
    assert code == 0, output
    assert "swap / rollover の計上: なし（ADR-0029）" in output
    assert "値の版" not in output


def test_the_review_fixture_has_the_values_of_the_committed_rules_version_3() -> None:
    """試験の作業場の版 3（版 2 の写しで行 3 だけ `FITS_WHEN_MODELED`）は、登録の PR 6-3 で版管理に
    足した版 3 と同じ解決済みの値（同じダイジェスト）。この試験は登録した版 3 を当てている。"""
    text = (REPO_ROOT / _RULES / "adoption_review_v2.yaml").read_text(encoding="utf-8")
    text = text.replace("\nversion: 2\n", "\nversion: 3\n").replace(
        _SWAP_V2, "swap_rollover: {rule: FITS_WHEN_MODELED}"
    )
    committed = REPO_ROOT / _RULES / "adoption_review_v3.yaml"
    _, fixture_digest = load_adoption_review_rules(committed, version=3, text=text)
    _, committed_digest = load_adoption_review_rules(committed, version=3)
    assert fixture_digest == committed_digest
