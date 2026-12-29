"""候補の組を走らせていない版を、読む側が止まらずに読み、正しい文を出すこと（D68 §3.3・§5.2）。

製品のコードは D68 §5.1 の順 3 まで、この形を書かない。人工の探索の実験（研究ポリシーの版 5 の形。
1 試行 × 2 fold。局面・取引の診断・基準との比べの成果物を持つ）を 1 回走らせ、候補の組の記録を
取り除いた物（`tests/fixtures/evaluation/standard_only.py`）を読ませる。値はすべて人工のもの。
"""

from __future__ import annotations

import io
import json
import shutil
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from odyssey_fx.app import composition, final_validation, parallel_search
from odyssey_fx.app.cli.main import main
from odyssey_fx.evaluation.adapters.fs_store import read_experiment_manifest
from odyssey_fx.evaluation.adapters.search_report import SEARCH_REPORT_HEADINGS
from odyssey_fx.evaluation.domain.experiment import ExperimentOutcome
from odyssey_fx.evaluation.domain.final_validation import FinalReason
from odyssey_fx.evaluation.domain.search import SearchVerdict
from tests.fixtures.evaluation.standard_only import drop_candidate
from tests.integration.app.test_search_parallel_variants import _reproduce, _run, _workspace
from tests.integration.app.test_search_parallel_variants import _Workspace as Workspace
from tools.viewer import research_viewer as rv

NOT_RUN = "標準の組が満たさなかったので、走らせていない"
#: 両組を走らせた版だけで、標準の組の診断の節に出る文。
OTHER_TABLE = "もう 1 つの組にも同じ表がある。"


@dataclass(frozen=True)
class _StandardOnly:
    setup: Workspace
    out: Path
    #: 候補の組を取り除く前のレポート。
    before: str
    outcome: ExperimentOutcome

    @property
    def directory(self) -> Path:
        return self.setup.directory(self.out)


@pytest.fixture(scope="module")
def alone(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_StandardOnly]:
    setup = _workspace(tmp_path_factory.mktemp("standard-only"), policy_version=5)
    out = setup.root / "out"
    code, output = _run(setup, out, "serial")
    assert code == 0, output
    before = (setup.directory(out) / "report.md").read_text(encoding="utf-8")
    outcome = drop_candidate(setup.directory(out), setup.ledger)
    code, output = _cli(["report", "--experiment-dir", str(setup.directory(out))], setup)
    assert code == 0, output
    yield _StandardOnly(setup=setup, out=out, before=before, outcome=outcome)


def _cli(args: list[str], setup: Workspace) -> tuple[int, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(["experiment", *args, "--repo-root", str(setup.workspace.repo)])
    return code, stdout.getvalue() + stderr.getvalue()


def _variant_parts(text: str) -> tuple[list[str], list[str]]:
    """レポートの組ごとの部分（標準の組の本文の並びと、候補の組の本文の並び）。"""
    standard: list[str] = []
    candidate: list[str] = []
    for section in text.split("\n## ")[1:]:
        for part in section.split("\n### ")[1:]:
            title, _, body = part.partition("\n")
            if title == "標準の組（standard）":
                standard.append(body.strip())
            elif title == "候補の組（candidate）":
                candidate.append(body.strip())
    return standard, candidate


def test_the_report_says_the_candidate_was_not_run_and_keeps_the_standard(
    alone: _StandardOnly,
) -> None:
    """候補の組の節は 1 行だけ。組の判定に「標準の組だけで決めた」を添え、標準の組の本文は、
    もう 1 つの組の表に触れる 1 文が無いことのほかは、両組を走らせたときと同じ。"""
    text = (alone.directory / "report.md").read_text(encoding="utf-8")
    assert [line for line in text.splitlines() if line.startswith("## ")] == list(
        SEARCH_REPORT_HEADINGS
    )
    standard, candidate = _variant_parts(text)
    assert candidate == [f"{NOT_RUN}。"] * 8
    before = _variant_parts(alone.before)[0]
    assert sum(part.count(OTHER_TABLE) for part in before) == 1
    assert standard == [part.replace(OTHER_TABLE, "") for part in before]
    assert "もう 1 つの組" not in text
    verdict = text.split("\n## ")[1]
    assert "（標準の組だけで決めた）" in verdict
    assert f"- 候補の組（candidate）の判定: {NOT_RUN}" in verdict
    assert "- 組の保留の印: 値なし（候補の組を走らせていない。" in verdict
    assert "組の間で割れた" not in text and "両組を評価し" not in text
    assert "最終検証に進める条件" in verdict and "満たさない（" in verdict


def test_the_run_screen_says_the_candidate_was_not_run(
    alone: _StandardOnly, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`experiment run` の画面: 候補の組は「走らせていない」。計算はせず、結末だけを差し替える。"""
    manifest = read_experiment_manifest(alone.directory)
    finished = SimpleNamespace(
        manifest=manifest,
        directory=alone.directory,
        expected_run_id=None,
        result=alone.outcome,
        report=alone.directory / "report.md",
        report_error=None,
    )
    monkeypatch.setattr(composition, "run_experiment", lambda **_: finished)
    code, output = _run(alone.setup, tmp_path / "out", "serial")
    assert code == 0, output
    assert "。標準の組だけで決めた）" in output
    assert "  standard の組の判定: INSUFFICIENT_EVIDENCE" in output
    assert "  候補の組: 走らせていない（標準の組が満たさなかったため）" in output
    assert "candidate の組の判定" not in output


def test_the_ledger_listing_reads_the_version(alone: _StandardOnly) -> None:
    code, output = _cli(["ledger", "--out", str(alone.out)], alone.setup)
    assert code == 0, output
    assert "| 走らせていない |" in output


def test_the_reproduction_runs_only_the_standard_variant(
    alone: _StandardOnly, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D68 §8 の仮決定 6: 標準の組だけをやり直して照らし、画面と理由の文にそう出す。並列でも、標準の
    組の中を 2 つの子に分けて走らせ、順番と同じ記録を書く。"""
    monkeypatch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
    reports = []
    for mode in ("serial", "parallel"):
        out = tmp_path / mode
        code, output = _reproduce(alone.setup, alone.directory, out, mode)
        assert code == 0, output
        assert "この版は候補の組を走らせていないので、標準の組だけを再現する" in output
        assert "標準の組だけを照らした" in output
        assert ("並列に再現する" in output) is (mode == "parallel")
        reports.append((out / "reproduction.json").read_bytes())
    assert reports[0] == reports[1]
    report = json.loads(reports[0])
    assert report["verdict"] == "REPRODUCED"
    assert {row["variant"] for row in report["items"]} == {"standard"}


def test_the_final_validation_refuses_it_because_it_does_not_meet_the_standard(
    alone: _StandardOnly,
) -> None:
    """申請の材料を読む所で止まらず、今と同じ「満たさないため」の理由で断る。"""
    facts = final_validation.ExperimentCandidates(alone.setup.workspace.repo).read(
        alone.directory, 1
    )
    assert facts.verdicts is not None and facts.verdicts.candidate is None
    assert facts.final_trials.candidate is None and facts.requirements.candidate is None
    # 組の判定が「満たす」と書かれていても、候補の組の結果が無ければ通さない。
    for combined in (facts.combined, SearchVerdict.MEETS_STANDARD):
        context: Any = SimpleNamespace(facts=replace(facts, combined=combined), key=facts.key)
        with pytest.raises(final_validation._Stop) as stopped:
            final_validation._eligibility(context)
        assert stopped.value.reason is FinalReason.NOT_MEETS_STANDARD


def test_the_research_screen_shows_the_version(alone: _StandardOnly, tmp_path: Path) -> None:
    """研究の画面: 「結果」と「診断」のタブが止まらず、候補の組は「走らせていない」。"""
    directory = tmp_path / "v1"
    shutil.copytree(alone.directory, directory)
    view = rv._run_version(directory)
    assert view.verdict == "INSUFFICIENT_EVIDENCE" and view.verdict_split is False
    assert view.candidate_not_run and view.net_signs is not None and view.net_signs[1] is None
    assert view.report is not None
    assert NOT_RUN in "".join(section.html for section in view.report.sections)
    assert "候補の組 ―（実行していない）" in view.diagnostics_html
    assert "この組の表 5・6・7・9 に並べた区分" in view.diagnostics_html
    assert "もう 1 つの組" not in view.diagnostics_html
