"""最終検証が使う後継の版を切り替える時期の検査と、前後の違いのツール（D50 の実装 PR 8）。

材料はすべて人工（一時の git の作業場。封印のデータ・成績は読まない）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from odyssey_fx.app.final_validation import FinalMode, FinalValidationRequest, final_validate
from odyssey_fx.app.final_validation_records import FINAL_LEDGER_PATH
from odyssey_fx.evaluation.domain.final_validation import FinalReason
from tests.fixtures.final_validation import FakeRunner, FinalWorkspace, build_workspace
from tests.fixtures.git_origin import isolate_git
from tests.fixtures.spread_final import handmade_successor
from tests.fixtures.spread_sealed import periods, write_base, write_configs
from tools.ops import successor_differences
from tools.ops.runner_ci.model import (
    Change,
    ChangeStatus,
    CheckInput,
    CheckResult,
    DictSnapshot,
    GitSnapshot,
    PullRequest,
    Status,
)
from tools.ops.runner_ci.switching import POINTERS, check_switching

pytestmark = pytest.mark.repo_inputs("docs/design/time_rules/")


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FinalWorkspace:
    isolate_git(monkeypatch, tmp_path / "githome")
    return build_workspace(tmp_path)


class _Candidates:
    def __init__(self, ws: FinalWorkspace) -> None:
        self.facts = ws.facts()

    def read(self, experiment_dir: Path, execution: int) -> object:
        return self.facts


def _final(ws: FinalWorkspace, mode: FinalMode = FinalMode.APPLY, *, fail: bool = False) -> object:
    return final_validate(
        FinalValidationRequest(
            experiment_dir=ws.experiment_dir,
            execution=1,
            repo_root=ws.repo,
            snapshots_root=ws.snapshots,
            out_root=ws.repo,
            by="人工の実行者",
            mode=mode,
        ),
        candidates=_Candidates(ws),  # type: ignore[arg-type]
        runner=FakeRunner(research=ws.research, fail_run=fail),
    ).reason


def _check(ws: FinalWorkspace, path: str) -> CheckResult:
    main = GitSnapshot(ws.repo, ws.git("rev-parse", "HEAD"))
    return check_switching(
        CheckInput(
            base=main,
            head=main,
            changes=(Change(path, ChangeStatus.MODIFIED),),
            pull_request=PullRequest("feat/switch", "switch", "", auto_merge=False),
        )
    )


def test_the_check_runs_only_when_a_pointer_changes(ws: FinalWorkspace) -> None:
    assert {
        "configs/spread/sealed_successor.yaml",
        "configs/swap/sealed_successor.yaml",
    } == POINTERS
    assert _check(ws, "docs/design/D50_time_varying_spread.md").status is Status.NOT_APPLICABLE


@pytest.mark.parametrize("path", sorted(POINTERS))
def test_a_candidate_with_a_used_seal_and_no_result_blocks_until_its_row_is_on_main(
    ws: FinalWorkspace, path: str
) -> None:
    assert _check(ws, path).status is Status.PASS  # 封印をまだ使っていない
    assert _final(ws, fail=True) is FinalReason.FINAL_RUN_FAILED
    blocked = _check(ws, path)
    assert blocked.status is Status.FAIL
    text = "\n".join(blocked.messages)
    assert "該当あり" in text and "失敗として閉じ" in text
    # 候補・許可・件数を書かない。
    assert ws.key.experiment_id not in text and ws.key.experiment_name not in text
    assert not any(character.isdigit() for character in text)
    # 失敗として閉じても、台帳の行が main に入るまでは数える。
    assert _final(ws, FinalMode.CLOSE_FAILED) is FinalReason.CLOSED_AS_FAILED
    assert _check(ws, path).status is Status.FAIL
    ws.commit_and_push("ledger row")
    assert _check(ws, path).status is Status.PASS


def test_unreadable_records_block_the_switch() -> None:
    change = (Change(min(POINTERS), ChangeStatus.ADDED),)
    ledger = FINAL_LEDGER_PATH.as_posix()
    folder = "data/snapshots/s-artificial"
    broken: list[dict[str, bytes]] = [
        {},
        {ledger: b"broken"},
        {ledger: b"", f"{folder}/access_log.jsonl": b"{}\n"},
        {
            ledger: b"",
            f"{folder}/access_log.jsonl": b"{}\n",
            f"{folder}/manifest.json": b"{}",
        },
    ]
    for files in broken:
        given = CheckInput(DictSnapshot(files), DictSnapshot(files), change, None)
        assert check_switching(given).status is Status.FAIL
    assert check_switching(CheckInput(None, DictSnapshot({}), change, None)).status is Status.FAIL
    empty = DictSnapshot({ledger: b"", f"{folder}/access_log.jsonl": b""})
    assert check_switching(CheckInput(empty, empty, change, None)).status is Status.PASS


# --- 切り替えの PR に貼る 3 行 --------------------------------------------------------------


def test_the_three_differences_are_written_from_the_two_records(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_configs(tmp_path)
    base = write_base(tmp_path)
    tables = tmp_path / "data" / "spread_tables"
    placed = [("HOLDOUT_SINCE_2024", item) for item in periods(2)]
    before = handmade_successor(tables, base, tmp_path, placed[:1]).version_id
    after = handmade_successor(tables, base, tmp_path, placed).version_id
    argv = ["--repo-root", str(tmp_path), "--after", after]
    assert successor_differences.main(argv) == 0
    first = capsys.readouterr().out.splitlines()
    assert len(first) == 3 and all("前の版は無い" in line for line in first)
    assert successor_differences.main([*argv, "--before", before]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "- ツールの版: oanda_spread_sealed_accept 1 → oanda_spread_sealed_accept 1（同じ）",
        "- 必要な日数: 4 → 4（同じ）",
        f"- 元の表の版: {base} → {base}（同じ）",
    ]
    changed = json.loads((tables / before / "manifest.json").read_text(encoding="utf-8"))
    changed["base"]["id"] = "8" * 64
    (tables / before / "manifest.json").write_text(json.dumps(changed), encoding="utf-8")
    assert successor_differences.main([*argv, "--before", before]) == 0
    assert "（違う）" in capsys.readouterr().out
    # 後継の版ではない版・無い版は読まない。
    for wrong in (base, "7" * 64):
        assert successor_differences.main(["--repo-root", str(tmp_path), "--after", wrong]) == 2
