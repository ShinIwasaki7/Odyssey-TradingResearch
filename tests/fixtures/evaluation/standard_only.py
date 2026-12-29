"""候補の組を実行していない版の記録を作る（D68 §3.3）。

製品のコードは D68 §5.1 の順 3 まで、この形を書かない。読む側のテストのために、人工の実験を両組とも
実行した本物の出力から、候補の組の記録を取り除いて作る。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from odyssey_fx.evaluation.adapters.fs_store import (
    EXPERIMENT_OUTCOME_FILE,
    LEDGER_BINDING_FILE,
    REPORT_FILE,
    SEARCH_DIRECTORY,
    ledger_line_bytes,
    read_experiment_outcome,
    read_trial_ledger_file,
    variant_directory,
)
from odyssey_fx.evaluation.application.ports import TrialLedgerContents
from odyssey_fx.evaluation.domain.experiment import ExperimentOutcome
from odyssey_fx.evaluation.domain.variant import Variant
from tests.fixtures.evaluation.trial_ledger import chain, version_4, without_candidate


def outcome_payload_without_candidate(payload: dict[str, Any]) -> dict[str, Any]:
    """結末記録の JSON から候補の組を取り除く（判定は標準の組のもの）。"""
    search = payload["search"]
    standard = search["variants"]["standard"]
    found = {
        **payload,
        "search": {
            **search,
            "variants": {"standard": standard, "candidate": None},
            "combined": {"verdict": standard["verdict"], "split": False, "hold": None},
        },
    }
    for name in ("regimes", "trade_diagnostics", "baseline_comparison"):
        if name in payload:
            found[name] = [item for item in payload[name] if item["variant"] == "standard"]
    return found


def drop_candidate(directory: Path, ledger: Path) -> ExperimentOutcome:
    """版のディレクトリと試行台帳（この版の始めと終わりの 2 行だけ）を、候補の組を実行していない形に
    書き換え、読み戻した結末記録を返す。レポートは消す（作り直す側がテストの対象）。"""
    path = directory / EXPERIMENT_OUTCOME_FILE
    payload = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(
        json.dumps(outcome_payload_without_candidate(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    search = directory / SEARCH_DIRECTORY
    shutil.rmtree(variant_directory(directory, Variant.CANDIDATE))
    for file in search.glob(f"*_{Variant.CANDIDATE.value}.json"):
        file.unlink()
    (directory / REPORT_FILE).unlink()

    contents = read_trial_ledger_file(ledger)
    assert isinstance(contents, TrialLedgerContents), contents
    started, finished = (line.entry for line in contents.lines)
    lines = chain([version_4(started), without_candidate(finished)])
    ledger.write_bytes(b"".join(ledger_line_bytes(line) for line in lines))
    binding = search / LEDGER_BINDING_FILE
    recorded = json.loads(binding.read_text(encoding="utf-8"))
    recorded["started_line_digest"]["hex"] = lines[0].digest.hex
    binding.write_text(json.dumps(recorded, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    outcome = read_experiment_outcome(directory)
    assert outcome is not None and outcome.search is not None
    assert outcome.search.variants.candidate is None
    return outcome
