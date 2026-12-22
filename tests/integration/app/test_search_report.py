"""探索の実験のレポートと `experiment report` / `reproduce` の探索の経路（段階5 実装 PR 5）。

D09 §11.5（9 見出しの書式）・§10.4（途中で止まった実行）・§10.12.3（束縛の照合 R1〜R7）・
§11.3 の6（「退避中」の印）・§11.4（終了コード。Q37 の登録簿）を、T02 の人工データの作業場で
確かめる。作業場・試験用の研究ポリシー版 3（2 fold。用途は機構の確認。**テスト用であり研究
ポリシーではない**）・探索の実験設定の作り方は `tests/integration/app/test_search_run.py` と同じ。

確かめること（D08 §7.4 の行の番号を括弧に書いた）:

- `experiment run` は最後にレポートを書き、9 つの見出しが同じ順に出る。1行目は用途で、機構の
  確認の版のレポートには「共通基準を満たす」の語が出ない（#17 の後半）。事前検査で止めた・事後
  検査に合格でない実験は1行目にその旨、2行目に用途（D09 §17.7.5 の3）。期間は単位を明示した
  表記、台帳の節の判定は日本語名とコード（§17.7.5 の7）。
- 同じ成果物からは同じバイト列（別の場所へ写しても同じ。時刻・絶対パスを入れない）。
- 照合の R1〜R7 の各状況の表示と終了コード（#22 の読む側）。R2・R4 は読込の誤り（終了コード 2）。
- 途中で止まった実行: 各単位の状態（中断・未試行・試行済み）と各 fold の状態を出し、検証済みの
  fold は最低条件の結果と取引件数の写しと「証拠の要件は未確定」だけ。判定・頻度区分は出さない
  （#25）。
- 取引が少ない fold で最低条件を割った事実が判定の欄に出る（#16 の後半）。
- 系譜で先行の実行を指す実験（改善後の実験）の判定の欄には「独立した確認ではない」の注記が
  出て、系譜の無い実験には出ない。保存済みの成果物から `experiment report` で作り直しても同じ
  （D13 §7.3、D14 §7.2 の E5）。
- 研究ポリシーの版の登録簿が無い・壊れている・版の要素が無い・ダイジェストが違うと、
  `experiment report` は終了コード 2 でレポートを書かない。`experiment run` の最後に読めなければ
  結末記録と台帳の行はそのままで終了コード 1（#26）。レポートの書き込みの失敗も同じ（§17.7.5 の8）。
- 「退避中」の印がある版は終了コード 2。`experiment reproduce` は探索の実験も再現する（2026-10-21
  改訂。D13-25 (a)）。結末記録の無い（途中で止まった）実験は終了コード 2。

最後まで通す実行は1回だけ行い（`base`）、ほかのテストはその成果物を写した基点で走らせる
（同じ設定の単位は既存の run と評価を再利用する。D07 §19.6）。台帳と登録簿は、レポートだけを
読むテストでは作業場の写し（別のリポジトリの根）を使い、作業場の台帳を壊さない。
"""

from __future__ import annotations

import io
import json
import re
import shutil
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from odyssey_fx.app import composition
from odyssey_fx.app.cli.main import main
from odyssey_fx.app.config import ConfigError
from odyssey_fx.app.config.trial_ledger_store import TRIAL_LEDGER_STORE_PATH
from odyssey_fx.common.canonical import digest
from odyssey_fx.evaluation.adapters.fs_store import (
    TRIAL_LEDGER_LOCK_PATH,
    FileSystemResultRepository,
    experiment_outcome_payload,
    read_experiment_manifest,
    read_experiment_outcome,
    read_selections,
    read_unit_records,
)
from odyssey_fx.evaluation.adapters.screening_artifact import write_screening
from odyssey_fx.evaluation.adapters.search_report import SEARCH_REPORT_HEADINGS
from odyssey_fx.evaluation.application import run_experiment
from odyssey_fx.evaluation.application.manifest import RunEvaluationId
from odyssey_fx.evaluation.application.screening_stage import unavailable_screening
from odyssey_fx.evaluation.domain import research_policy
from odyssey_fx.evaluation.domain.metrics import CountValue, MetricId
from odyssey_fx.evaluation.domain.search import (
    Comparator,
    ConditionOutcome,
    ConditionResult,
    ConditionScope,
    SufficiencyShortfall,
    SufficiencyShortfallKind,
    TrialPhase,
    TrialUnitKey,
)
from odyssey_fx.evaluation.domain.variant import VARIANTS, Variant
from tests.fixtures.acceptance.t02_workspace import (
    T02Workspace,
    build_workspace,
    install_candidate,
)
from tests.fixtures.evaluation import fake_s3, screening_market
from tests.fixtures.evaluation.research_policies import (
    TEST_BASIS_V4,
    append_registry_entry,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import (
    TWO_FOLD_SPLIT,
    install_policy_v3,
    write_search_experiment,
)
from tools.viewer import research_viewer as rv
from tools.viewer.markdown_html import inline

#: 4 試行ともコンパイルが通る2軸（`test_search_run.py` と同じ）。
AXES = (
    "    - {instance: m15_ema, parameter: period, values: [10, 20]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10, 20]}"
)
_REGISTRY = Path("configs/policies/research/registry.yaml")
_LEDGER = Path("research/trial_ledger.jsonl")
_MECHANISM_PURPOSE = "用途: 機構の確認（共通基準の判定ではない。最終検証に進めない）"


@pytest.fixture(scope="module")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> T02Workspace:
    """試験用の研究ポリシー版 3（機構の確認）・版 4（試行数の上限 3）・版 5（共通基準の判定。
    スワップを書かない第 5 版の形）。

    探索の実験は両組の snapshot を書く（2026-10-21 改訂）。用途が共通基準の判定の版 5 は、前提の
    記録の snapshot が実験の両組と役割ごとに一致しないと読込で拒否されるので、作業場の 2 つの
    snapshot を書く（D13-16 (a)・仮置き 21）。
    """
    root = tmp_path_factory.mktemp("t02-search-report")
    built = build_workspace(root)
    candidate = install_candidate(built, root / "candidate")
    install_policy_v3(built.repo)
    install_policy_v3(built.repo, version=4, trials=3)
    basis = TEST_BASIS_V4.replace("1" * 64, built.snapshot_id).replace("2" * 64, candidate)
    text = policy_v3_text(
        version=5,
        replace={"split": TWO_FOLD_SPLIT, "purpose": "  purpose: STANDARD", "basis": basis},
    )
    # 版 5 の形。経路の全体の水準に PROFIT_FACTOR ≥ 1.2（D24 §7.1 の値の写し）も書く。
    line = '        - {metric: NET_RETURN_RATE, comparator: GE, threshold: "-1"}'
    assert text.count(line) == 1
    text = text.replace(
        line, line + '\n        - {metric: PROFIT_FACTOR, comparator: GE, threshold: "1.2"}'
    )
    write_policy(built.repo, "research_policy", 5, text)
    append_registry_entry(built.repo, "research_policy", 5)
    return built


def _reset_ledger(workspace: T02Workspace) -> Path:
    ledger = workspace.repo / _LEDGER
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_bytes(b"")
    (workspace.repo / TRIAL_LEDGER_LOCK_PATH).unlink(missing_ok=True)
    return ledger


@pytest.fixture(autouse=True)
def empty_ledger(workspace: T02Workspace) -> Iterator[Path]:
    ledger = _reset_ledger(workspace)
    yield ledger
    (workspace.repo / TRIAL_LEDGER_LOCK_PATH).unlink(missing_ok=True)


def _cli(args: list[str]) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(args)
    return code, stdout.getvalue(), stderr.getvalue()


def _run(workspace: T02Workspace, out: Path, name: str, **kwargs: Any) -> tuple[int, str]:
    experiment = write_search_experiment(
        workspace.repo, f"{name}.yaml", experiment_id=name, axes=AXES, **kwargs
    )
    code, stdout, stderr = _cli(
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
        ]
    )
    return code, stdout + stderr


def _run_derived(
    workspace: T02Workspace,
    out: Path,
    name: str,
    origin: str,
    execution: int,
    policy_version: int = 3,
) -> tuple[int, str]:
    """系譜（`lineage`）で `origin` の実行 `execution` を指す探索の実験を走らせる（D13 §7.1）。"""
    experiment = write_search_experiment(
        workspace.repo,
        f"{name}.yaml",
        experiment_id=name,
        axes=AXES,
        policy_version=policy_version,
    )
    with experiment.open("a", encoding="utf-8") as stream:
        stream.write(
            "lineage:\n"
            f"  derived_from: {{experiment_id: {origin}, execution: {execution}}}\n"
            "  change_kinds: [PARAMETERS]\n"
            '  note: "テスト用の系譜"\n'
        )
    code, stdout, stderr = _cli(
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
        ]
    )
    return code, stdout + stderr


def _report(directory: Path, repo: Path | None) -> tuple[int, str]:
    args = ["experiment", "report", "--experiment-dir", str(directory)]
    if repo is not None:
        args += ["--repo-root", str(repo)]
    code, stdout, stderr = _cli(args)
    return code, stdout + stderr


def _version(out: Path, name: str, version: int = 1) -> Path:
    return out / "runs" / "experiments" / name / f"v{version}"


@dataclass(frozen=True)
class _Base:
    out: Path
    ledger: bytes
    report: str


@pytest.fixture(scope="module")
def base(workspace: T02Workspace, tmp_path_factory: pytest.TempPathFactory) -> _Base:
    """2 × 2 × 2 fold を最後まで通した1回の実行（機構の確認の版 3）。"""
    _reset_ledger(workspace)
    out = tmp_path_factory.mktemp("report-base")
    code, output = _run(workspace, out, "base")
    assert code == 0, output
    return _Base(
        out=out,
        ledger=(workspace.repo / _LEDGER).read_bytes(),
        report=(_version(out, "base") / "report.md").read_text(encoding="utf-8"),
    )


def _repo_copy(workspace: T02Workspace, tmp_path: Path, ledger: bytes) -> Path:
    """登録簿と台帳だけを持つ別のリポジトリの根（レポートが読むのはこの2つだけ）。"""
    repo = tmp_path / "repo"
    (repo / _REGISTRY).parent.mkdir(parents=True)
    shutil.copy(workspace.repo / _REGISTRY, repo / _REGISTRY)
    (repo / _LEDGER).parent.mkdir(parents=True)
    (repo / _LEDGER).write_bytes(ledger)
    return repo


def _copy_base(base: _Base, tmp_path: Path) -> Path:
    """`base` の成果物の基点を丸ごと写す（実験の記録と run・評価の成果物）。"""
    out = tmp_path / "out"
    shutil.copytree(base.out, out)
    return out


def _seeded(base: _Base, tmp_path: Path) -> Path:
    """run と評価の成果物だけを写した基点（実験の記録は写さない）。"""
    out = tmp_path / "seeded"
    (out / "runs").mkdir(parents=True)
    for entry in (base.out / "runs").iterdir():
        if entry.name != "experiments":
            shutil.copytree(entry, out / "runs" / entry.name)
    return out


def _rewrite_outcome(directory: Path, **changes: Any) -> None:
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    search = replace(outcome.search, **changes)
    payload = experiment_outcome_payload(replace(outcome, search=search))
    (directory / "experiment_outcome.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _rewrite_standard_variant(directory: Path, **changes: Any) -> None:
    """結末記録の標準の組の値（`VariantOutcome`）だけを書き換える（2026-10-21 改訂）。"""
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    variants = outcome.search.variants
    search = replace(
        outcome.search, variants=replace(variants, standard=replace(variants.standard, **changes))
    )
    payload = experiment_outcome_payload(replace(outcome, search=search))
    (directory / "experiment_outcome.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _sections(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("## ")]


def _section(text: str, number: int) -> str:
    start = text.index(SEARCH_REPORT_HEADINGS[number - 1])
    if number == len(SEARCH_REPORT_HEADINGS):
        return text[start:]
    return text[start : text.index(SEARCH_REPORT_HEADINGS[number])]


# --- 書式・用途・決定論（#17 の後半）---------------------------------------------------------


def test_17_the_report_has_the_nine_headings_and_starts_with_the_purpose(base: _Base) -> None:
    text = base.report
    assert text.startswith("# 実験レポート: base 版 1\n")
    assert "保存済みの成果物だけから作った表示" in text
    assert _sections(text) == list(SEARCH_REPORT_HEADINGS)
    first = _section(text, 1).splitlines()
    assert first[2] == "用途: 機構の確認（共通基準の判定ではない。最終検証に進めない）"
    assert "- 判定: 機構の確認: " in _section(text, 1)
    assert "（機構確認用）" in _section(text, 1)
    assert "共通基準を満たす" not in text
    assert "合格" not in "".join(_sections(text)) and "採用" not in text


def test_periods_and_ledger_verdicts_are_shown_for_people(base: _Base) -> None:
    """期間は単位を明示した表記（小数の日ではない）、台帳の節の判定は日本語名とコード
    （D09 §11.5 の表の下の注記・順8。§17.7.5 の7）。"""
    text = base.report
    folds = _section(text, 3)
    assert "観測期間（日）" not in folds and "| 観測期間 |" in folds
    assert re.search(r"\| \d+日(\d+時間)?(\d+分)? \|", folds), folds
    assert not re.search(r"\d+\.\d+ 日", text)
    assert re.search(r"この番号の結末の行: あり（判定 [^（`]+（`[A-Z_]+`））", _section(text, 8))


def test_the_same_artifacts_give_the_same_bytes_anywhere(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """`experiment report` は run が書いたものと同じバイト列を作り（何もしない）、別の場所へ写した
    成果物と台帳からも同じバイト列になる（時刻・絶対パスを入れない。D07 §22.1）。"""
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    out = _copy_base(base, tmp_path)
    directory = _version(out, "base")
    code, output = _report(directory, repo)
    assert code == 0, output
    assert "既存のレポートと内容が同じなので何もしていない" in output
    (directory / "report.md").unlink()
    assert _report(directory, repo)[0] == 0
    assert (directory / "report.md").read_text(encoding="utf-8") == base.report


def test_a_standard_purpose_report_shows_the_current_version_and_turns_older_when_registered(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """用途が共通基準の判定の版: 1行目と「現行」。登録簿に新しい版が足されると「旧版」になり、
    内容の違うレポートは退避してから書く（D09 §10.11 の2・§11.5）。"""
    out = _seeded(base, tmp_path)
    code, output = _run(workspace, out, "standard", policy_version=5)
    assert code == 0, output
    directory = _version(out, "standard")
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert _section(text, 1).splitlines()[2] == "用途: 共通基準の判定"
    assert "版 5（現行）" in text
    assert "この判定は研究履歴の中の検証区間で共通基準を満たしたかどうかを示すもの" in text

    repo = _repo_copy(workspace, tmp_path, (workspace.repo / _LEDGER).read_bytes())
    entry = (repo / _REGISTRY).read_text(encoding="utf-8").splitlines()[-1]
    (repo / _REGISTRY).write_text(
        (repo / _REGISTRY).read_text(encoding="utf-8")
        + entry.replace("version: 5", "version: 6")
        + "\n",
        encoding="utf-8",
    )
    code, output = _report(directory, repo)
    assert code == 0, output
    assert "退避（report.<n>.md）してから書いた" in output
    assert "版 5（旧版）" in (directory / "report.md").read_text(encoding="utf-8")
    assert (directory / "report.1.md").read_text(encoding="utf-8") == text


# --- 照合 R1〜R7（#22 の読む側）---------------------------------------------------------------


def test_r1_a_search_rejected_by_the_pre_run_checks_reports_that_nothing_was_searched(
    workspace: T02Workspace, tmp_path: Path
) -> None:
    code, output = _run(workspace, tmp_path, "rejected", policy_version=4)
    assert code == 3, output
    text = (_version(tmp_path, "rejected") / "report.md").read_text(encoding="utf-8")
    assert _sections(text) == list(SEARCH_REPORT_HEADINGS)
    verdict = _section(text, 1)
    # 1行目に拒否の旨、2行目に用途（D09 §11.5 の順1。§17.7.5 の3）
    assert verdict.splitlines()[2] == "**探索は行っていない（事前検査で止めた）**"
    assert verdict.splitlines()[4] == _MECHANISM_PURPOSE
    assert "trial_count_within_limit" in verdict
    assert "事前検査で止めたので台帳に書いていない" in _section(text, 8)
    assert "探索を行っていない" in _section(text, 3)


def test_r2_a_missing_binding_with_start_records_is_a_read_error(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    directory = _version(_copy_base(base, tmp_path), "base")
    (directory / "search" / "ledger_execution.json").unlink()
    (directory / "report.md").unlink()
    code, output = _report(directory, repo)
    assert code == 2, output
    assert "R2" in output
    assert not (directory / "report.md").exists()


def test_r3_a_run_stopped_before_the_binding_reports_without_the_counts(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    directory = _version(_copy_base(base, tmp_path), "base")
    for name in ("experiment_outcome.json", "report.md"):
        (directory / name).unlink()
    shutil.rmtree(directory / "search")
    code, output = _report(directory, repo)
    assert code == 0, output
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert "この実行と台帳の行を対応付けられない（実行番号の記録が無い）" in _section(text, 8)
    assert "照合できないので出せない" in _section(text, 7)
    assert "未着手" in _section(text, 3) and "`NOT_STARTED`" in _section(text, 3)


@pytest.mark.parametrize("case", ["experiment_id", "execution"])
def test_r4_a_binding_that_disagrees_with_its_generation_is_a_read_error(
    workspace: T02Workspace, base: _Base, tmp_path: Path, case: str
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    directory = _version(_copy_base(base, tmp_path), "base")
    path = directory / "search" / "ledger_execution.json"
    if case == "experiment_id":
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["experiment_id"] = digest("another experiment").hex
        path.write_text(json.dumps(payload), encoding="utf-8")
    else:
        _rewrite_outcome(directory, ledger_execution=2)
    before = (directory / "report.md").read_bytes()
    code, output = _report(directory, repo)
    assert code == 2, output
    assert "R4" in output
    assert (directory / "report.md").read_bytes() == before
    assert not (directory / "report.1.md").exists()


def test_r4_an_unreadable_binding_is_a_read_error(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    directory = _version(_copy_base(base, tmp_path), "base")
    (directory / "search" / "ledger_execution.json").write_text("not json", encoding="utf-8")
    assert _report(directory, repo)[0] == 2


def test_r5_an_unreadable_ledger_is_written_in_the_ledger_section(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    repo = _repo_copy(workspace, tmp_path, b"not json\n")
    directory = _version(_copy_base(base, tmp_path), "base")
    code, output = _report(directory, repo)
    assert code == 0, output
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert "台帳が読めない" in _section(text, 8) and "LINE_CORRUPT" in _section(text, 8)


def test_r6_a_ledger_without_the_started_line_reports_without_the_counts(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    repo = _repo_copy(workspace, tmp_path, b"")
    directory = _version(_copy_base(base, tmp_path), "base")
    code, output = _report(directory, repo)
    assert code == 0, output
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert "台帳にこの実行の開始の行が無い" in _section(text, 8)
    assert "- (a)" not in _section(text, 8) and "- (b)" not in _section(text, 8)
    assert "照合できないので出せない" in _section(text, 7)


def test_r6_a_started_line_with_another_digest_reports_without_the_counts(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """R6 の2つ目の状況: 開始の行はあるが、digest が束縛の記録の started_line_digest と違う。"""
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    directory = _version(_copy_base(base, tmp_path), "base")
    path = directory / "search" / "ledger_execution.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    recorded = payload["started_line_digest"]
    if isinstance(recorded, dict):
        assert recorded["hex"] != "0" * 64
        recorded["hex"] = "0" * 64
    else:
        assert recorded != "0" * 64
        payload["started_line_digest"] = "0" * 64
    path.write_text(json.dumps(payload), encoding="utf-8")
    code, output = _report(directory, repo)
    assert code == 0, output
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert "台帳のこの実行の開始の行が成果物の記録と違う" in _section(text, 8)
    assert "- (a)" not in _section(text, 8) and "- (b)" not in _section(text, 8)
    assert "照合できないので出せない" in _section(text, 7)


def test_r7_and_15_the_counts_see_only_the_lines_before_the_started_line(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """同じ検証区間を見る2つ目の実験は (a) で1件・4試行、(b) で1つ目を判定とともに数える。1つ目の
    レポートは、後から台帳が伸びても 0 件のまま（#15 の後半）。比較の前提は全項目を出す。"""
    out = _seeded(base, tmp_path)
    assert _run(workspace, out, "first")[0] == 0
    first = (_version(out, "first") / "report.md").read_text(encoding="utf-8")
    assert _run(workspace, out, "second")[0] == 0
    second = (_version(out, "second") / "report.md").read_text(encoding="utf-8")
    assert "0 件、試行の累計 0" in _section(first, 8)
    assert "1 件、試行の累計 4" in _section(second, 8)
    assert "| first | 1 | 1 |" in _section(second, 8)
    assert "- この番号の結末の行: あり" in _section(second, 8)
    for name in ("research_policy_ref", "snapshot_ref", "account", "env_digest"):
        assert f"| {name} |" in _section(second, 7)

    code, output = _report(_version(out, "first"), workspace.repo)
    assert code == 0, output
    assert "既存のレポートと内容が同じなので何もしていない" in output

    with (workspace.repo / _LEDGER).open("ab") as stream:
        stream.write(b'{"entry": {"eve')
    assert _report(_version(out, "second"), workspace.repo)[0] == 0
    text = (_version(out, "second") / "report.md").read_text(encoding="utf-8")
    assert "末尾に書きかけの行がある（数えていない。次の追記で切り詰められる）" in text


_NOT_INDEPENDENT = (
    "- この判定の検証区間は、系譜の先行の実行が既に見た区間を含む（独立した確認ではない）。"
)


def test_a_derived_experiment_is_marked_not_an_independent_confirmation(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """系譜で先行の実行を指す実験は、判定の欄に D13 §7.3 の注記が出る（同じ検証区間を見るため）。
    系譜の無い元の実験には出ない。注記は描画時に台帳の開始の行から決めるので、レポートを消して
    `experiment report` で作り直しても同じバイト列になる（D14 §7.2 の E5）。"""
    out = _seeded(base, tmp_path)
    assert _run(workspace, out, "origin")[0] == 0
    origin = read_experiment_manifest(_version(out, "origin")).experiment_id.hex
    code, output = _run_derived(workspace, out, "derived", origin, 1)
    assert code == 0, output
    first = (_version(out, "origin") / "report.md").read_text(encoding="utf-8")
    second_path = _version(out, "derived") / "report.md"
    second = second_path.read_text(encoding="utf-8")
    assert _NOT_INDEPENDENT not in first
    assert "独立した確認ではない" not in first
    assert _NOT_INDEPENDENT in _section(second, 1).splitlines()
    assert second.count("独立した確認ではない") == 1

    second_path.unlink()
    code, output = _report(_version(out, "derived"), workspace.repo)
    assert code == 0, output
    assert second_path.read_text(encoding="utf-8") == second


def test_the_research_viewer_hides_the_five_verdict_notes_but_the_report_keeps_them(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """研究の画面（`tools/viewer/research_viewer.py`）は、判定の節の注記 5 つを出さず、ほかの箇条は
    出す。`report.md` には 5 つとも残る（D30-15。2026-12-02 夜の人間の指示）。本物の書き手で書いた
    レポートで確かめるので、書き手の字句が変わって画面の書き出しと合わなくなると落ちる。

    5 つが揃うのは、用途が共通基準の判定の版（版 5）で、系譜が先行の実行を指す実験。用途が機構の
    確認の版（`base`）の定型の注記は人間が挙げていないので出し続ける（D30 の仮置き 45）。
    """
    out = _seeded(base, tmp_path)
    assert _run(workspace, out, "origin6", policy_version=5)[0] == 0
    origin = read_experiment_manifest(_version(out, "origin6")).experiment_id.hex
    code, output = _run_derived(workspace, out, "derived6", origin, 1, policy_version=5)
    assert code == 0, output
    text = (_version(out, "derived6") / "report.md").read_text(encoding="utf-8")
    items = [line[2:] for line in _section(text, 1).splitlines() if line.startswith("- ")]
    hidden = [
        [item for item in items if item.startswith(prefix)] for prefix in rv.HIDDEN_VERDICT_NOTES
    ]
    assert [len(found) for found in hidden] == [1] * 5, items
    kept = [item for item in items if not item.startswith(rv.HIDDEN_VERDICT_NOTES)]
    assert any(item.startswith("組の判定: ") for item in kept), kept
    assert any(item.startswith("判定: ") for item in kept), kept
    shown = rv._report(text).sections[0].html
    for found in hidden:
        assert inline(found[0]) not in shown
    for item in kept:
        assert inline(item) in shown

    mechanism = rv._report(base.report).sections[0].html
    assert "最終検証に進める条件" in _section(base.report, 1)
    assert "最終検証に進める条件" not in mechanism
    assert "この判定は仕組みの動作を確かめたもので" in mechanism


# --- 途中で止まった実行（#25）-------------------------------------------------------------------


def test_25_an_interrupted_run_shows_unit_and_fold_states_without_a_verdict(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """fold 0 は検証済み、fold 1 は選定区間の試行 0 の開始記録だけ（中断）で残りは未試行。"""
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    out = _copy_base(base, tmp_path)
    directory = _version(out, "base")
    for name in ("experiment_outcome.json", "report.md"):
        (directory / name).unlink()
    # 標準の組の fold 1 の途中で止まった形にする（候補の組と経路の区間はまだ始まっていない。
    # 組の順は標準 → 候補、組の中は全 fold の後に経路。改訂 PR の仮置き 35 (a)）。
    shutil.rmtree(directory / "search" / "candidate")
    search = directory / "search" / "standard"
    shutil.rmtree(search / "path")
    for name in ("trial_units.parquet", "trial_metrics.parquet", "selection_f1.json"):
        (search / name).unlink()
    for path in sorted((search / "units").iterdir()):
        if path.name.startswith("f1_") and path.name != "f1_TRAIN_t0.start.json":
            path.unlink()
    code, output = _report(directory, repo)
    assert code == 0, output
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert _sections(text) == list(SEARCH_REPORT_HEADINGS)
    assert "- 判定: 未確定（途中で止まった）" in _section(text, 1)
    whole = _section(text, 3)
    # 組ごとに出す（2026-10-21 改訂）。ここで見るのは標準の組の本文。
    states = whole[whole.index("### 標準の組") : whole.index("### 候補の組")]
    for value in ("`ABORTED`", "`NOT_STARTED`", "`COMPLETED`"):
        assert value in states
    assert "中断（`ABORTED`）" in states and "未試行（`NOT_STARTED`）" in states
    assert "検証済み" in states and "証拠の要件は未確定（頻度区分が決まっていない）" in states
    selected = read_selections(directory, Variant.STANDARD)[0].selected_trial_index
    assert selected is not None
    assert f"| f0_VALIDATION_t{selected} |" in states
    # 検証区間の取引件数は、検証区間の試行記録が指す評価の TRADE_COUNT の写し（Q36 決定）。
    record = read_unit_records(directory, Variant.STANDARD)[1][
        TrialUnitKey(
            variant=Variant.STANDARD,
            fold_index=0,
            phase=TrialPhase.VALIDATION,
            trial_index=selected,
        )
    ]
    metrics = FileSystemResultRepository(root=out).read_evaluation_metrics(
        record.run_id, RunEvaluationId(record.run_evaluation_id)
    )
    assert isinstance(metrics, tuple)
    count = next(item.value for item in metrics if item.metric_id is MetricId.TRADE_COUNT)
    assert isinstance(count, CountValue)
    fold_rows = [line for line in states.splitlines() if line.startswith("| 0 |")]
    assert len(fold_rows) == 1, fold_rows
    assert fold_rows[0].split("|")[7].strip() == str(count.count), fold_rows[0]
    assert "MAX_DRAWDOWN_MTM_RATE LE 0.2: " in states
    assert "頻度区分: " not in text
    # 選定記録の無い fold 1（中断）を、指標の計算可否の節で候補なしと取り違えない。
    availability = _section(text, 4)
    assert "- fold 1: 候補なし" not in availability
    assert "- fold 1: 検証区間の単位が終わっていない" in availability
    # 候補の組はまだ始まっていない（未着手）。
    candidate = whole[whole.index("### 候補の組") :]
    assert "未着手" in candidate
    assert "未確定（途中で止まった）" in _section(text, 6)
    assert "頑健性の表は出さない" in _section(text, 9)
    assert "- この番号の結末の行: あり" in _section(text, 8)


# --- 取引が少ない fold での違反（#16 の後半）----------------------------------------------------


def test_16_a_floor_breached_with_few_trades_is_shown_in_the_verdict_section(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    directory = _version(_copy_base(base, tmp_path), "base")
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    standard = outcome.search.variants.standard
    selected = standard.selections[0].selected_trial_index
    assert selected is not None
    breach = ConditionResult(
        scope=ConditionScope.FOLD_FLOOR,
        fold_index=0,
        metric=MetricId.MAX_DRAWDOWN_MTM_RATE,
        statistic=None,
        comparator=Comparator.LE,
        threshold=Decimal("0.2"),
        observed=Decimal("0.5"),
        outcome=ConditionOutcome.NOT_MET,
        unavailable_reason=None,
    )
    others = tuple(item for item in standard.condition_results if item.fold_index != 0)
    shortfall = SufficiencyShortfall(
        kind=SufficiencyShortfallKind.FLOOR_NOT_MET_TRADES_BELOW,
        fold_index=0,
        trial_index=selected,
        metric=None,
        reason=None,
        required=5,
        observed=0,
    )
    rest = tuple(item for item in standard.shortfalls if item.fold_index != 0)
    _rewrite_standard_variant(
        directory,
        condition_results=(breach, *others),
        shortfalls=tuple(sorted((shortfall, *rest), key=lambda item: item.key)),
    )
    code, output = _report(directory, repo)
    assert code == 0, output
    text = (directory / "report.md").read_text(encoding="utf-8")
    verdict = _section(text, 1)
    assert "最低条件を割った fold がある（取引が少ないため判定は証拠不足）" in verdict
    assert "| 0 | MAX_DRAWDOWN_MTM_RATE | 0.5 | LE 0.2 | 0 | 5 |" in verdict
    assert "取引が少ないため証拠不足として扱った" in _section(text, 2)
    assert "証拠不足（最低条件を割った）" in _section(text, 3)


# --- 登録簿（#26）・退避中の印・事後検査 ----------------------------------------------------------


def _registry_missing(path: Path) -> None:
    path.unlink()


def _registry_broken(path: Path) -> None:
    path.write_text("entries: [\n", encoding="utf-8")


def _registry_without_version(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(
        "\n".join(line for line in lines if "version: 3," not in line) + "\n", encoding="utf-8"
    )


def _registry_other_digest(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    lines = [
        line.replace(line.split("digest: '")[1][:64], "0" * 64) if "version: 3," in line else line
        for line in text.splitlines()
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _registry_other_purpose(path: Path) -> None:
    """版 3 の要素の用途だけを書き換える（ダイジェストは据え置き。D09 §10.9 の照合 (5)）。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    changed = [
        line.replace("MECHANISM_CHECK", "STANDARD") if "version: 3," in line else line
        for line in lines
    ]
    assert changed != lines
    path.write_text("\n".join(changed) + "\n", encoding="utf-8")


_REGISTRY_DAMAGE = {
    "missing": _registry_missing,
    "other_purpose": _registry_other_purpose,
    "broken": _registry_broken,
    "no_element": _registry_without_version,
    "other_digest": _registry_other_digest,
}


@pytest.mark.parametrize("case", sorted(_REGISTRY_DAMAGE))
def test_26_an_unreadable_registry_stops_the_report_with_exit_code_2(
    workspace: T02Workspace, base: _Base, tmp_path: Path, case: str
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    _REGISTRY_DAMAGE[case](repo / _REGISTRY)
    directory = _version(_copy_base(base, tmp_path), "base")
    (directory / "report.md").write_text("an earlier report\n", encoding="utf-8")
    code, output = _report(directory, repo)
    assert code == 2, output
    assert (directory / "report.md").read_text(encoding="utf-8") == "an earlier report\n"
    assert not (directory / "report.1.md").exists()


def test_26_the_run_ends_with_exit_code_1_when_the_registry_cannot_be_read_at_the_end(
    workspace: T02Workspace, base: _Base, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実行の最後のレポートで登録簿が読めなければ、結末記録と台帳の行はそのままでレポートを
    書かず、成果の表示の後に終了コード 1（D09 §11.4。Q37）。"""

    def unreadable(path: Path) -> Any:
        raise ConfigError("the registry vanished during the run")

    monkeypatch.setattr(composition, "load_research_policy_registry", unreadable)
    out = _seeded(base, tmp_path)
    code, output = _run(workspace, out, "late_registry")
    assert code == 1, output
    assert "実験の結末: COMPLETED" in output
    assert "the registry vanished during the run" in output
    directory = _version(out, "late_registry")
    assert read_experiment_outcome(directory) is not None
    assert not (directory / "report.md").exists()
    events = [
        json.loads(line)["entry"]["event"]
        for line in (workspace.repo / _LEDGER).read_text(encoding="utf-8").splitlines()
    ]
    assert events == ["STARTED", "FINISHED"]


def test_the_run_ends_with_exit_code_1_when_the_report_cannot_be_written_at_the_end(
    workspace: T02Workspace, base: _Base, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """登録簿に限らず、レポートの書き込みの失敗でも、結末記録と台帳の行は取り消さずに原因を
    表示して終了コード 1（D09 §11.4。§17.7.5 の8）。直した後は `experiment report` で作る。"""

    def unwritable(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError("the disk refused the report")

    monkeypatch.setattr(composition, "write_search_report", unwritable)
    out = _seeded(base, tmp_path)
    code, output = _run(workspace, out, "late_write")
    assert code == 1, output
    assert "実験の結末: COMPLETED" in output
    assert "PermissionError: the disk refused the report" in output
    assert "experiment report" in output
    directory = _version(out, "late_write")
    assert read_experiment_outcome(directory) is not None
    assert not (directory / "report.md").exists()
    events = [
        json.loads(line)["entry"]["event"]
        for line in (workspace.repo / _LEDGER).read_text(encoding="utf-8").splitlines()
    ]
    assert events == ["STARTED", "FINISHED"]
    monkeypatch.undo()
    code, output = _report(directory, workspace.repo)
    assert code == 0, output
    assert (directory / "report.md").exists()


def test_a_retreat_marker_stops_the_report_with_exit_code_2(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    directory = _version(_copy_base(base, tmp_path), "base")
    (directory / "retreat_in_progress.json").write_text(
        json.dumps({"schema_version": 1, "n": 1}), encoding="utf-8"
    )
    before = (directory / "report.md").read_bytes()
    code, output = _report(directory, repo)
    assert code == 2, output
    assert "退避の途中で止まった。同じ版を `experiment run` で再実行すると回復する" in output
    assert (directory / "report.md").read_bytes() == before


def test_a_unit_failing_a_post_run_check_is_listed_first(
    workspace: T02Workspace, base: _Base, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = research_policy.check_evaluation_rule

    def failing(expected: int, observed: int) -> Any:
        return original(expected, observed + 1)

    monkeypatch.setattr(run_experiment, "check_evaluation_rule", failing)
    out = _seeded(base, tmp_path)
    code, output = _run(workspace, out, "postrun")
    assert code == 4, output
    text = (_version(out, "postrun") / "report.md").read_text(encoding="utf-8")
    verdict = _section(text, 1)
    # 1行目に不合格の旨、2行目に用途（D09 §11.5 の順1。§17.7.5 の3）
    assert verdict.splitlines()[2] == "**記録の検査（事後検査）に合格でない単位がある**"
    assert verdict.splitlines()[4] == _MECHANISM_PURPOSE
    # 単位の名前の前に組を付ける（2026-10-21 改訂。両組の単位と経路の区間を並べる）。
    assert "| standard f0_TRAIN_t0 | evaluation_rule_matches | FAILED |" in verdict
    assert "| candidate f0_TRAIN_t0 | evaluation_rule_matches | FAILED |" in verdict


def test_an_unreadable_aggregate_table_is_written_as_unreadable_not_raised(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """集約表が読めなければ、例外にせず該当する欄に「読めない（理由）」と書く（終了コード 0）。"""
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    directory = _version(_copy_base(base, tmp_path), "base")
    (directory / "search" / "standard" / "trial_metrics.parquet").write_bytes(b"not a parquet file")
    code, output = _report(directory, repo)
    assert code == 0, output
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert "読めない（" in _section(text, 3)
    assert str(tmp_path) not in text


# --- reproduce（2026-10-21 改訂: 探索の実験も再現する。D13-25 (a)）------------------------------


def _reproduce(workspace: T02Workspace, directory: Path, target: Path) -> tuple[int, str, str]:
    return _cli(
        [
            "experiment",
            "reproduce",
            "--experiment-dir",
            str(directory),
            "--snapshots",
            str(workspace.repo / "data/snapshots"),
            "--out",
            str(target),
            "--repo-root",
            str(workspace.repo),
        ]
    )


def test_reproduce_re_runs_a_search_experiment_in_another_root(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """探索の実験の別プロセスでの再現（D13-25 (a)、D07 §21 の改訂。実装 PR の仮置き 57）。

    変えていない環境では、両組の独立口座の単位・選定・経路の区間がすべて一致し、全体の判定は
    `REPRODUCED`（終了コード 0）。報告には単位・選定・区間ごとの照合の行がある。
    """
    directory = _version(_copy_base(base, tmp_path), "base")
    target = tmp_path / "reproduced"
    code, stdout, stderr = _reproduce(workspace, directory, target)
    assert code == 0, stdout + stderr
    assert "判定: REPRODUCED" in stdout
    report = json.loads((target / "reproduction.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "REPRODUCED"
    items = report["items"]
    assert {item["verdict"] for item in items} == {"REPRODUCED"}
    assert {item["variant"] for item in items} == {"standard", "candidate"}
    assert {item["item"] for item in items} == {"UNIT", "SELECTION", "SEGMENT"}


def test_reproduce_refuses_a_search_experiment_without_an_outcome(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """結末記録の無い（途中で止まった）探索の実験には再現する結果が無い。終了コード 2 で、
    reproduction.json を書かない（D07 §21.2 の手順1）。"""
    directory = _version(_copy_base(base, tmp_path), "base")
    (directory / "experiment_outcome.json").unlink()
    target = tmp_path / "reproduced"
    code, stdout, stderr = _reproduce(workspace, directory, target)
    assert code == 2, stdout + stderr
    assert "結末記録が無い" in stderr
    assert not (target / "reproduction.json").exists()


# --- 試行台帳の置き場が S3 のとき（D37 §5.4.1、人間の決定 2026-12-06 の控え §49）---------------


@pytest.fixture
def s3_declared(workspace: T02Workspace) -> Iterator[Path]:
    """作業場の台帳の置き場の宣言を S3 にする（試験の後に消して手元のファイルへ戻す）。"""
    path = workspace.repo / TRIAL_LEDGER_STORE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"schema_version: 1\nstore: s3\ns3:\n  bucket: {fake_s3.BUCKET}\n  profile: ledger-test\n",
        encoding="utf-8",
    )
    yield path
    path.unlink(missing_ok=True)


def _fake_s3(monkeypatch: pytest.MonkeyPatch) -> fake_s3.FakeS3Client:
    """合成が作る S3 の client を偽物に差し替える（AWS を呼ばない。D37 の仮置き 59）。"""
    client = fake_s3.FakeS3Client(fake_s3.FakeLedgerObject(b""))
    monkeypatch.setattr(composition, "s3_client", lambda *, profile: client)
    return client


def test_with_an_s3_ledger_the_run_end_report_counts_and_marks_from_the_s3_ledger(
    workspace: T02Workspace,
    base: _Base,
    tmp_path: Path,
    empty_ledger: Path,
    s3_declared: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """宣言が S3 の間、`experiment run` の最後のレポートは、計算が台帳を書いたのと同じ S3 の台帳
    の物から台帳を読む。手元の台帳のファイル（空のまま）は読まないので、試行の数え方 (a)(b) と
    「独立した確認ではない」の注記が出る（人間の決定 2026-12-06、D37 §5.4.1）。同じ台帳のバイトを
    手元のファイルに置いて `experiment report` で作り直したものと、バイトまで同じ。"""
    client = _fake_s3(monkeypatch)
    out = _seeded(base, tmp_path)
    code, output = _run(workspace, out, "s3origin")
    assert code == 0, output
    origin = read_experiment_manifest(_version(out, "s3origin")).experiment_id.hex
    code, output = _run_derived(workspace, out, "s3derived", origin, 1)
    assert code == 0, output
    assert empty_ledger.read_bytes() == b""
    report_path = _version(out, "s3derived") / "report.md"
    text = report_path.read_text(encoding="utf-8")
    assert "1 件、試行の累計 4" in _section(text, 8)
    assert "| s3origin | 1 | 1 |" in _section(text, 8)
    assert "| research_policy_ref |" in _section(text, 7)
    assert _NOT_INDEPENDENT in _section(text, 1).splitlines()
    assert "照合できない" not in text

    ledger = client.target.data
    assert ledger is not None
    empty_ledger.write_bytes(ledger)
    s3_declared.unlink()
    report_path.unlink()
    code, output = _report(_version(out, "s3derived"), workspace.repo)
    assert code == 0, output
    assert report_path.read_text(encoding="utf-8") == text


def test_with_an_s3_ledger_unreachable_at_the_end_the_report_says_it_cannot_read_it(
    workspace: T02Workspace,
    base: _Base,
    tmp_path: Path,
    empty_ledger: Path,
    s3_declared: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """結末の行を書いた後に S3 の台帳が読めなくなったら、手元のファイルへ逃げずに、手元の台帳が
    読めないときと同じ扱い（D09 §10.12.3 の R5）: 「8. 試行台帳」に読めない理由を書き、数え方
    (a)(b) と比較の前提を出さず、判定の欄に「示せない」の 1 行を出す（黙って欄を落とさない）。
    結末記録と台帳の行はそのまま。"""
    client = _fake_s3(monkeypatch)
    puts: list[str] = []

    def gate(step: str) -> None:
        if step.endswith(".put_object"):
            puts.append(step)
        elif len(puts) >= 2:
            raise fake_s3.client_error("AccessDenied", 403, "GetObject")

    client.gate = gate
    out = _seeded(base, tmp_path)
    code, output = _run(workspace, out, "s3late")
    assert code == 0, output
    assert len(puts) == 2
    assert empty_ledger.read_bytes() == b""
    directory = _version(out, "s3late")
    assert read_experiment_outcome(directory) is not None
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert "台帳が読めない" in _section(text, 8) and "FILE_UNREADABLE" in _section(text, 8)
    assert f"s3://{fake_s3.BUCKET}/{fake_s3.KEY}" in _section(text, 8)
    assert "- (a)" not in _section(text, 8) and "- (b)" not in _section(text, 8)
    assert "照合できないので出せない" in _section(text, 7)
    assert "既に見たかを示せない" in _section(text, 1)


# --- 研究ポリシーの版 5 以上の判定と表示（D24 §3・§4・§9。実装 PR 4-2）-------------------------


def test_a_v5_search_records_the_loss_side_conditions_and_shows_them(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    """試験用の版 5 で、実際の run の成果物から経路の取引の集合（恒等式つき）・近傍の
    床・損失の集中・割り引いた確率を組み立てて結末記録に残し、レポートの順 2・3・5 に出す。
    判定の値そのもの（人工データの成績）は確かめない。"""
    out = _seeded(base, tmp_path)
    code, output = _run(workspace, out, "lossside", policy_version=5)
    assert code == 0, output
    directory = _version(out, "lossside")
    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    for variant in VARIANTS:
        result = outcome.search.variants.of(variant)
        kinds = {type(item).__name__ for item in result.condition_results}
        assert {
            "NeighborConditionResult",
            "ProfitFactorResult",
            "LossConcentrationResult",
            "DeflatedDownsideResult",
        } <= kinds
        path = result.path
        assert type(path).__name__ == "PathSummaryV5"
        trades = getattr(path, "trades", None)
        assert trades is not None
        assert trades.closed_count == path.trade_count
        assert trades.settlement_count == sum(row.settlement_count for row in path.segments)
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert "当てなかった条件" in _section(text, 2)
    assert "近傍の床（選定区間。判定に使う。D24 §3.5）" in _section(text, 3)
    aggregate = _section(text, 5)
    for heading in (
        "経路の取引の集合と PROFIT_FACTOR",
        "損失の集中（D24 §3.4）",
        "試行数で割り引いた確率",
    ):
        assert heading in aggregate


# --- 前さばきの小見出し（D46 §9.1・§9.2、実装 PR 5） -------------------------------------------


def _screened_copy(base: _Base, tmp_path: Path) -> tuple[Path, Path]:
    """`base` の成果物の写しと、その版の `screening/`（人工の前さばきの結果を置く所）。"""
    out = tmp_path / "out"
    shutil.copytree(base.out, out)
    version = _version(out, "base")
    return version, version / "screening"


def _write_screening(directory: Path) -> None:
    artifact = unavailable_screening(
        replace(screening_market.meta(), experiment_name="base", experiment_version=1),
        rejected_trials=(),
        reason="人工の理由",
    )
    write_screening(directory, artifact)


def test_the_report_shows_the_screening_only_when_the_version_has_one(
    workspace: T02Workspace, base: _Base, tmp_path: Path
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    assert "前さばき" not in base.report
    version, screening = _screened_copy(base, tmp_path)
    _write_screening(screening)
    code, output = _report(version, repo)
    assert code == 0, output
    text = (version / "report.md").read_text(encoding="utf-8")
    heading = "#### 前さばき（判定に使わない）"
    assert text.count(heading) == 1
    # 標準の組の側だけ・「基準との比べ」の後（決定 D46-N4）。
    standard, candidate = text.split("## 9. 診断", 1)[1].split("### 候補の組（candidate）", 1)
    assert heading not in candidate
    section = standard.split(heading, 1)
    assert "#### 基準との比べ（判定に使わない）" in section[0]
    assert "##### 前さばきを出せなかった" in section[1] and "人工の理由" in section[1]
    assert "`screening.json`" in section[1]
    # 足した行のほかは変わらない（判定・表・台帳の節は同じ）。
    kept = iter(text.splitlines())
    assert all(line in kept for line in base.report.splitlines())
    # 作り直しても同じバイト列。
    code, _ = _report(version, repo)
    assert code == 0
    assert (version / "report.md").read_text(encoding="utf-8") == text


@pytest.mark.parametrize("body", [b"\xff", b"[]", b"{}", pytest.param(b"[" * 200_000, id="nested")])
def test_a_broken_screening_does_not_stop_the_report(
    workspace: T02Workspace, base: _Base, tmp_path: Path, body: bytes
) -> None:
    repo = _repo_copy(workspace, tmp_path, base.ledger)
    version, screening = _screened_copy(base, tmp_path)
    _write_screening(screening)
    (screening / "screening.json").write_bytes(body)
    code, output = _report(version, repo)
    assert code == 0, output
    text = (version / "report.md").read_text(encoding="utf-8")
    assert "前さばきの結果を表示できない（`screening.json` の形が違う）" in text
