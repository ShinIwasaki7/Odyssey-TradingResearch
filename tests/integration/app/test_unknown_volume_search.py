"""出来高を読む戦略の探索が、順番でも並列でも、同じ理由で実行の前に止まること
（D06 §10.5 の手順2b）。

人工の部品（`volume_component.py`）を使う戦略 B と、T02 の人工データ（出所は `histdata`）で、本番の
結線（`app.composition`）を通す。
"""

from __future__ import annotations

import hashlib
import io
import json
import secrets
import shutil
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from odyssey_fx.app import composition, parallel_search
from odyssey_fx.app.cli.main import main
from tests.fixtures.acceptance.t02_workspace import accept_candidate, build_workspace
from tests.fixtures.evaluation.research_policies import (
    append_registry_entry,
    policy_v3_text,
    write_policy,
)
from tests.fixtures.evaluation.search_experiments import TWO_FOLD_SPLIT, write_search_experiment
from tests.fixtures.strategy import volume_component

#: 並列で実行できる分け方（`test_search_parallel_variants.py` と同じ）。
SPLIT = TWO_FOLD_SPLIT.replace('train_length: "4d"', 'train_length: "6d"').replace(
    'validation_length: "4d"', 'validation_length: "3d"'
)
ONE_TRIAL = (
    "    - {instance: m15_ema, parameter: period, values: [10]}\n"
    "    - {instance: stop_level, parameter: lookback, values: [10]}"
)


def test_serial_and_parallel_searches_refuse_the_volume_reader_alike(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets, "token_hex", lambda size: "ab" * size)
    monkeypatch.setattr(parallel_search, "free_memory_bytes", lambda: 1 << 50)
    monkeypatch.setattr(composition, "search_stage_work", volume_component.stage_work)
    workspace = build_workspace(tmp_path)
    repo = workspace.repo
    strategy = repo / "configs/strategies/strategy_b_v1.yaml"
    text = strategy.read_text(encoding="utf-8")
    old = (
        '    component: "extreme_price"\n    component_version: 1\n    inputs:\n'
        '      prices:\n        - "market:USDJPY/1h/bid:LOW"\n'
    )
    assert text.count(old) == 1
    new = old.replace("extreme_price", volume_component.COMPONENT_ID)
    new += '      volumes:\n        - "market:USDJPY/1h/bid:VOLUME"\n'
    strategy.write_text(text.replace(old, new), encoding="utf-8")
    write_policy(repo, "research_policy", 3, policy_v3_text(version=3, replace={"split": SPLIT}))
    append_registry_entry(repo, "research_policy", 3)
    ledger = repo / "research" / "trial_ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    experiment = write_search_experiment(
        repo,
        "volume.yaml",
        experiment_id="volume",
        policy_version=3,
        axes=ONE_TRIAL,
        max_trials=1,
        candidate_snapshot=accept_candidate(workspace, tmp_path / "candidate"),
    )
    out = tmp_path / "out"

    def search(mode: str) -> tuple[int, dict[str, str], bytes]:
        ledger.write_bytes(b"")
        shown = io.StringIO()
        argv = ["experiment", "run", "--experiment", str(experiment), "--out", str(out)]
        argv += ["--snapshots", str(repo / "data/snapshots"), "--repo-root", str(repo)]
        with volume_component.volume_component():
            with redirect_stdout(shown), redirect_stderr(shown):
                code = main([*argv, "--variant-mode", mode])
        assert ("並列に実行する" in shown.getvalue()) is (mode == "parallel"), shown.getvalue()
        reports = [
            json.loads(path.read_text(encoding="utf-8"))["capability_report"]
            for path in out.glob("runs/*/manifest.json")
        ]
        assert reports
        for report in reports:
            assert report["runnable"] is False
            (reason,) = report["diagnostics"]
            assert "stop_level.volumes" in reason and "histdata" in reason
            counts = [item["provenance_counts"] for item in report["sources"]]
            assert counts and all(entry[0]["source"] == "histdata" for entry in counts)
        tree = {
            path.relative_to(out).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in out.rglob("*")
            if path.is_file()
        }
        return code, tree, ledger.read_bytes()

    serial = search("serial")
    shutil.move(out, tmp_path / "out-serial")
    assert search("parallel") == serial
