"""別々に定義された同じ値・同じ意味の定数の組が等しいこと（D35 §4.3 の PR 1-1 の 2。付録 A の
ARCH-5・OPS-3・APP-3・ARCH-11・SWAP-6）。

D35 の段階 3（定数を 1 か所に。PR 3-1）で寄せる前の守りで、寄せた後も残す。組ごとに、書く場所の
すべてで値が等しいことと、いまの値を固定する（寄せても値は変えない。D35 §1.4 の 1）。統合しない
組（`ODYSSEY`・`VERSION_MANIFEST_SCHEMA`・原ファイルの名前・`SEALED_FROM`）も等しいことだけを
固定する。

定数の名前が同じでも値か型が違うもの（`run_experiment.EXIT_REFUSED` = 2、`cli/main.py` の
`_EXIT_REFUSED` = 5、もとの `tools/viewer/trade_charts.py` の `SEALED_FROM` の `datetime` 型
（D41 の実装 PR 5 でツールごと消した）、
`app/parallel_search.py` の列挙型の `PARALLEL`・`SERIAL`）は組に入れない（D35 の仮置き 11 と
§4.3 の表）。1 回限りのツールの定数も入れない（D35 §4.3 の PR 1-1 の「やらないこと」）。
"""

from __future__ import annotations

import argparse
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import MISSING, dataclass, fields
from datetime import date
from pathlib import Path
from typing import Any

import pytest

import tools.ops.claude_review as claude_review
import tools.ops.research_runner.probe as probe
import tools.ops.run_experiment as run_experiment
from odyssey_fx.app import (
    candidate_fixation,
    final_validation,
    final_validation_records,
    swap_sealed,
)
from odyssey_fx.app.cli import main as cli
from odyssey_fx.app.config import experiment_v2
from odyssey_fx.backtest.engine import phases
from odyssey_fx.evaluation.adapters import fs_store
from odyssey_fx.evaluation.domain import (
    deflated_sharpe,
    experiment,
    normal_distribution,
    quality_permit,
)
from odyssey_fx.marketdata.application import refill_aggregation
from odyssey_fx.marketdata.domain import refill_manifest, swap_source
from odyssey_fx.strategy.runtime import evaluator
from tools.ops.research_runner import (
    adapters,
    bundle,
    detached,
    gate,
    resources,
    runner,
    runs,
    workers,
)
from tools.ops.runner_ci import ledgers, routine
from tools.ops.swap_discrepancy import sources as discrepancy_sources
from tools.ops.swap_ingest import early_r
from tools.ops.swap_ingest import stages as ingest_stages
from tools.ops.swap_ingest import store as ingest_store


def _default(cls: type[Any], name: str) -> object:
    """データクラスの項目の既定値。"""
    (found,) = (item for item in fields(cls) if item.name == name)
    assert found.default is not MISSING, f"{cls.__name__}.{name} has no default"
    return found.default


def _subcommand(parser: argparse.ArgumentParser, *names: str) -> argparse.ArgumentParser:
    for name in names:
        (action,) = (
            item for item in parser._actions if isinstance(item, argparse._SubParsersAction)
        )
        parser = action.choices[name]
    return parser


def _option_default(parser: argparse.ArgumentParser, option: str) -> object:
    (action,) = (item for item in parser._actions if option in item.option_strings)
    return action.default


@dataclass(frozen=True)
class Group:
    """等しいはずの定数の組（`places` は「書く場所の名前」と値の対）。"""

    name: str
    expected: object
    places: tuple[tuple[str, object], ...]


def _groups() -> tuple[Group, ...]:
    parser = cli.build_parser()
    plan = _subcommand(parser, "data", "refill", "plan")
    finalize = _subcommand(parser, "data", "refill", "finalize")
    roles = (
        "ROLE_EXPERIMENT",
        "ROLE_STRATEGY",
        "ROLE_RESEARCH_POLICY",
        "ROLE_CALENDAR",
        "ROLE_TIMEFRAMES",
    )
    role_values = ("experiment", "strategy", "research_policy", "calendar", "timeframes")
    phase_names = ("PHASE_P5_ORDER_INTENT", "PHASE_POST_FILL_EVALUATION", "PHASE_RUN_END")
    phase_values = ("P5_ORDER_INTENT", "POST_FILL_EVALUATION", "RUN_END")
    exits = (("EXIT_OK", 0), ("EXIT_FAILED", 1), ("EXIT_READ_ERROR", 2))
    odyssey_head = ("uv", "run", "--frozen", "odyssey-fx")
    trial, review, final = (
        "research/trial_ledger.jsonl",
        "research/adoption_reviews.jsonl",
        "research/final_validations.jsonl",
    )
    return (
        *(
            Group(
                name,
                value,
                (
                    ("app/config/experiment_v2", getattr(experiment_v2, name)),
                    ("evaluation/domain/experiment", getattr(experiment, name)),
                ),
            )
            for name, value in zip(roles, role_values, strict=True)
        ),
        *(
            Group(
                name,
                value,
                (
                    ("backtest/engine/phases", getattr(phases, name)),
                    ("strategy/runtime/evaluator", getattr(evaluator, name)),
                ),
            )
            for name, value in zip(phase_names, phase_values, strict=True)
        ),
        Group(
            "REFILL_AGGREGATION_RULE_VERSION",
            "refill_ticks_v1",
            (
                (
                    "marketdata/application/refill_aggregation",
                    refill_aggregation.REFILL_AGGREGATION_RULE_VERSION,
                ),
                (
                    "marketdata/domain/refill_manifest",
                    refill_manifest.REFILL_AGGREGATION_RULE_VERSION,
                ),
            ),
        ),
        Group(
            "_PPF_BOUND",
            40,
            (
                ("evaluation/domain/deflated_sharpe", deflated_sharpe._PPF_BOUND),
                ("evaluation/domain/normal_distribution", normal_distribution._PPF_BOUND),
            ),
        ),
        Group(
            "REPORT_FILE",
            "report.md",
            (
                ("app/final_validation_records", final_validation_records.REPORT_FILE),
                ("evaluation/adapters/fs_store", fs_store.REPORT_FILE),
            ),
        ),
        *(
            Group(
                name,
                value,
                (
                    ("app/final_validation", getattr(final_validation, name)),
                    ("app/candidate_fixation", getattr(candidate_fixation, name)),
                    ("app/cli/main", getattr(cli, f"_{name}")),
                ),
            )
            for name, value in exits
        ),
        Group(
            "EXIT_REFUSED",
            7,
            (
                ("app/final_validation", final_validation.EXIT_REFUSED),
                ("app/candidate_fixation", candidate_fixation.EXIT_REFUSED),
            ),
        ),
        Group(
            "TRIAL_LEDGER",
            trial,
            (
                ("research_runner/gate", gate.TRIAL_LEDGER),
                ("research_runner/runner", runner.TRIAL_LEDGER),
                ("research_runner/bundle", bundle.TRIAL_LEDGER),
                ("runner_ci/routine LEDGER_PATHS[0]", routine.LEDGER_PATHS[0]),
                ("runner_ci/ledgers LEDGERS[0]", ledgers.LEDGERS[0][1]),
            ),
        ),
        Group(
            "REVIEW_LEDGER",
            review,
            (
                ("research_runner/runner", runner.REVIEW_LEDGER),
                ("research_runner/bundle", bundle.REVIEW_LEDGER),
                ("runner_ci/routine LEDGER_PATHS[1]", routine.LEDGER_PATHS[1]),
                ("runner_ci/ledgers LEDGERS[1]", ledgers.LEDGERS[1][1]),
            ),
        ),
        Group(
            "FINAL_LEDGER",
            final,
            (
                ("research_runner/runner", runner.FINAL_LEDGER),
                ("runner_ci/routine LEDGER_PATHS[2]", routine.LEDGER_PATHS[2]),
                ("runner_ci/ledgers LEDGERS[2]", ledgers.LEDGERS[2][1]),
            ),
        ),
        Group(
            "LEDGER_PATHS (the whole list)",
            (trial, review, final),
            (
                ("runner_ci/routine LEDGER_PATHS", routine.LEDGER_PATHS),
                ("runner_ci/ledgers LEDGERS", tuple(path for _, path, _ in ledgers.LEDGERS)),
            ),
        ),
        Group(
            "CANDIDATE_FIXES",
            "research/candidate_fixes/",
            (
                ("research_runner/runner", runner.CANDIDATE_FIXES),
                ("runner_ci/routine", routine.CANDIDATE_FIXES),
            ),
        ),
        Group(
            "ODYSSEY",
            odyssey_head,
            (
                ("research_runner/gate ODYSSEY", gate.ODYSSEY),
                (
                    "research_runner/adapters LocalEvaluation.odyssey",
                    _default(adapters.LocalEvaluation, "odyssey"),
                ),
                ("research_runner/runner Ports.odyssey", _default(runner.Ports, "odyssey")),
                (
                    "research_runner/workers ClaudeWorkers.odyssey",
                    _default(workers.ClaudeWorkers, "odyssey"),
                ),
            ),
        ),
        Group(
            "EXIT_NOT_STARTED",
            127,
            (
                ("research_runner/detached", detached.EXIT_NOT_STARTED),
                ("tools/ops/run_experiment", run_experiment.EXIT_NOT_STARTED),
            ),
        ),
        Group(
            "EXIT_TIMED_OUT",
            124,
            (
                ("research_runner/detached", detached.EXIT_TIMED_OUT),
                ("tools/ops/run_experiment", run_experiment.EXIT_TIMED_OUT),
            ),
        ),
        Group(
            "PARALLEL",
            "parallel",
            (
                ("research_runner/resources", resources.PARALLEL),
                ("research_runner/runs", runs.PARALLEL),
            ),
        ),
        Group(
            "SERIAL",
            "serial",
            (
                ("research_runner/resources", resources.SERIAL),
                ("research_runner/runs", runs.SERIAL),
            ),
        ),
        Group(
            "data refill --datasource default",
            Path("configs/datasources/legacy_merged_csv_v1.yaml"),
            (
                ("data refill plan", _option_default(plan, "--datasource")),
                ("data refill finalize", _option_default(finalize, "--datasource")),
            ),
        ),
        Group(
            "data refill --timeframes default",
            Path("configs/calendars/timeframes_v1.yaml"),
            (
                ("data refill plan", _option_default(plan, "--timeframes")),
                ("data refill finalize", _option_default(finalize, "--timeframes")),
            ),
        ),
        Group(
            "SWAP_RAW_ROOT / SWAP_SEALED_RAW_ROOT",
            ("data", "raw", "oanda_swap"),
            (
                ("app/swap_sealed SWAP_RAW_ROOT", swap_sealed.SWAP_RAW_ROOT),
                (
                    "evaluation/domain/quality_permit SWAP_SEALED_RAW_ROOT",
                    quality_permit.SWAP_SEALED_RAW_ROOT,
                ),
            ),
        ),
        Group(
            "VERSION_MANIFEST_SCHEMA",
            "odyssey.swap_table.manifest.v1",
            (
                ("app/swap_sealed", swap_sealed.VERSION_MANIFEST_SCHEMA),
                ("tools/ops/swap_ingest/stages", ingest_stages.VERSION_MANIFEST_SCHEMA),
                ("tools/ops/swap_ingest/early_r", early_r.VERSION_MANIFEST_SCHEMA),
            ),
        ),
        Group(
            "SWAP_SOURCE_FILE_NAME / SOURCE_FILE_NAME",
            "Tokyo-mt4-and-mt5swaps.csv",
            (
                ("app/swap_sealed SWAP_SOURCE_FILE_NAME", swap_sealed.SWAP_SOURCE_FILE_NAME),
                ("tools/ops/swap_ingest/store SOURCE_FILE_NAME", ingest_store.SOURCE_FILE_NAME),
            ),
        ),
        Group(
            "SEALED_FROM",
            date(2024, 1, 1),
            (
                ("marketdata/domain/swap_source", swap_source.SEALED_FROM),
                ("tools/ops/swap_discrepancy/sources", discrepancy_sources.SEALED_FROM),
            ),
        ),
    )


GROUPS = _groups()


@pytest.mark.parametrize("group", GROUPS, ids=[group.name for group in GROUPS])
def test_every_place_of_a_duplicated_constant_has_the_same_value(group: Group) -> None:
    assert len(group.places) >= 2, group.name
    for place, value in group.places:
        assert type(value) is type(group.expected), (group.name, place, value)
        assert value == group.expected, (group.name, place, value)


# --- 子プロセスの環境から外す `CLAUDECODE`（関数の中の文字列なので、外した結果で比べる） ----------


def _removed_by_claude_review(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> set[str]:
    seen: list[dict[str, str] | None] = []

    def fake(args: list[str], cwd: Path, **kwargs: Any) -> str:
        seen.append(kwargs.get("env"))
        return ""

    monkeypatch.setattr(claude_review, "run_command", fake)
    claude_review.run_claude("prompt", tmp_path, timeout=1.0)
    (env,) = seen
    assert env is not None
    return set(os.environ) - set(env)


def _removed_by_probe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> set[str]:
    seen: list[Mapping[str, str]] = []

    def fake(command: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(list(command), 0, stdout=b"")

    # `probe` は `subprocess.run` をモジュールの属性として呼ぶ（差し替えはこのテストの中だけ）。
    monkeypatch.setattr(subprocess, "run", fake)
    probe._launch_real(["claude"], tmp_path, {})
    (env,) = seen
    return set(os.environ) - set(env)


def test_both_launchers_remove_the_same_session_mark_from_the_child_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`claude_review.run_claude` と Voyager Research Engine の `probe._launch_real` が
    外す環境変数が同じ。"""
    monkeypatch.setenv("CLAUDECODE", "1")
    by_review = _removed_by_claude_review(monkeypatch, tmp_path)
    by_probe = _removed_by_probe(monkeypatch, tmp_path)
    assert by_review == by_probe == {"CLAUDECODE"}
