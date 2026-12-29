"""最終検証の記録の全文の固定（D35 §4.3 の PR 1-4 の 2。付録 A の TEST-06）。

リファクタリング（D35 の段階 2・3）の前後で、最終検証が書く記録のバイト列が変わらないことを守る。
最終検証の受入テストの人工の作業場（`tests/fixtures/final_validation.py`）で、1 回目の申請が最後まで
通る場面（`test_final_validation.py` の受入テスト 1 と同じ）を 1 回通し、次のファイルを期待値
（`tests/golden/records/final_validation/`）とバイト列で比べる。

- 記録 `permit.json`・最終検証の記録 `final_evaluation.json`・人が読む記録 `report.md`・試みの記録
  `attempts.jsonl`（`<実験の版>/final/1/` の全ファイル）
- 最終検証の台帳 `research/final_validations.jsonl`（この申請の 1 行）

**最終検証の手順の振る舞いは固定しない**（記録の中身だけ。決定 6）。手順の振る舞いは既存の
`test_final_validation.py` が確かめている。

実行ごとに変わる値は、テストの側で固定するか、比べる前に印へ置き換える（`SUBSTITUTED` に列挙する）:

- 現在時刻と許可の識別子（乱数）: `final_validate` の差し替え口 `now`・`new_id` に、テストの中の
  固定の列を渡す。モジュールの中の名前（`_now`・`_new_id`）を差し替えないので、段階 3 で時刻と
  乱数の補助を 1 か所に寄せても効き続ける（D35 の仮置き 13・PR 3-2 の完了条件）。
- 消費の commit の時刻: 環境変数 `GIT_COMMITTER_DATE`・`GIT_AUTHOR_DATE` で固定する。
- 消費の commit の識別子と、それを含む最終検証の記録の SHA-256: commit の識別子は作業場の木の全体
  （リポジトリから写す `.gitignore` などを含む）で決まり、最終検証の記録とは別の理由で変わるので、
  値を確かめてから印に置き換える（`SUBSTITUTED`）。

値はすべて人工（封印の snapshot は manifest だけの人工の形、run は人工の `FakeRunner`）で、
実データ・成績を持たない。期待値に現れる 2024 年以降の日付は人工の partition の期間で、
市場の値ではない。
"""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Callable
from pathlib import Path
from typing import Final

import pytest

from odyssey_fx.app.final_validation import (
    EXIT_OK,
    CandidateFacts,
    FinalMode,
    FinalValidationRequest,
    final_validate,
)
from odyssey_fx.app.final_validation_records import (
    ATTEMPTS_FILE,
    FINAL_EVALUATION_FILE,
    FINAL_LEDGER_PATH,
    PERMIT_FILE,
    REPORT_FILE,
    final_directory,
)
from odyssey_fx.common.time import UtcTime
from tests.fixtures.final_validation import FakeRunner, build_workspace
from tests.fixtures.git_origin import isolate_git

pytestmark = pytest.mark.repo_inputs("docs/design/time_rules/")

#: 期待値の保存先（本 PR の仮置き）。
GOLDEN: Final = Path(__file__).resolve().parents[2] / "golden" / "records" / "final_validation"

#: 消費の commit の時刻（環境変数で固定する。人工の値で、固定時点 T_FIX より後）。
COMMIT_DATE: Final = "2025-02-01T00:00:00Z"

#: 比べる前に印へ置き換える値（印 → 何か）。値そのものはテストの中で別に確かめる。
SUBSTITUTED: Final = {
    "<consumption-commit>": "消費の commit の識別子（作業場の木の全体で決まる）",
    "<final-evaluation-sha256>": (
        "台帳の行の最終検証の記録の SHA-256（commit の識別子を含む記録の値）"
    ),
}

#: 比べる `final/<実行番号>/` のファイルと、最終検証の台帳の期待値のファイル名。
FINAL_FILES: Final = (PERMIT_FILE, FINAL_EVALUATION_FILE, REPORT_FILE, ATTEMPTS_FILE)
LEDGER_GOLDEN: Final = "final_validations.jsonl"


class _Candidates:
    """人工の候補の事実（記録票・結末記録の代わり。`test_final_validation.py` と同じ）。"""

    def __init__(self, facts: CandidateFacts) -> None:
        self.facts = facts

    def read(self, experiment_dir: Path, execution: int) -> CandidateFacts:
        assert execution == self.facts.key.execution
        return self.facts


def _sequence_now() -> Callable[[], UtcTime]:
    """1 秒ずつ進む固定の時刻の列。"""
    moments = (UtcTime.parse(f"2025-02-01T00:00:{second:02d}Z") for second in itertools.count())
    return lambda: next(moments)


def _sequence_ids() -> Callable[[], str]:
    """固定の識別子の列（16 進 32 文字。`secrets.token_hex(16)` と同じ形）。"""
    numbers = itertools.count(1)
    return lambda: f"{next(numbers):032x}"


def _apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """作業場を作って 1 回目の申請を通し、比べるファイルのバイト列（印に置き換えた後）を返す。"""
    isolate_git(monkeypatch, tmp_path / "githome")
    monkeypatch.setenv("GIT_COMMITTER_DATE", COMMIT_DATE)
    monkeypatch.setenv("GIT_AUTHOR_DATE", COMMIT_DATE)
    ws = build_workspace(tmp_path)
    facts = ws.facts()
    outcome = final_validate(
        FinalValidationRequest(
            experiment_dir=ws.experiment_dir,
            execution=facts.key.execution,
            repo_root=ws.repo,
            snapshots_root=ws.snapshots,
            out_root=ws.repo,
            by="人工の実行者",
            mode=FinalMode.APPLY,
        ),
        candidates=_Candidates(facts),
        runner=FakeRunner(research=ws.research),
        now=_sequence_now(),
        new_id=_sequence_ids(),
    )
    assert outcome.exit_code == EXIT_OK, outcome.detail
    commit = outcome.commit
    assert commit is not None and len(commit) == 40
    final = final_directory(ws.experiment_dir, facts.key.execution)
    assert sorted(path.name for path in final.iterdir()) == sorted(FINAL_FILES)
    files = {name: (final / name).read_bytes() for name in FINAL_FILES}
    ledger = (ws.repo / FINAL_LEDGER_PATH).read_bytes()
    (row,) = [json.loads(line) for line in ledger.splitlines()]
    record_sha256 = hashlib.sha256(files[FINAL_EVALUATION_FILE]).hexdigest()
    assert row["final_evaluation_sha256"] == record_sha256
    assert row["consumption_commit"] == commit
    files[LEDGER_GOLDEN] = ledger.replace(record_sha256.encode(), b"<final-evaluation-sha256>")
    found = {
        name: data.replace(commit.encode(), b"<consumption-commit>") for name, data in files.items()
    }
    # 置き換えた後に、保存先の絶対パスが残っていない（期待値が一時ディレクトリに依らない）。
    assert not any(str(tmp_path).encode() in data for data in found.values())
    return found


def test_the_final_validation_records_match_the_golden_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = _apply(tmp_path, monkeypatch)
    assert sorted(found) == sorted(path.name for path in GOLDEN.iterdir())
    for name, data in found.items():
        assert data == (GOLDEN / name).read_bytes(), name


def test_the_substituted_marks_appear_where_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """印は列挙した値を書く場所にだけ現れる（置き換えが記録の他の値を消していないことの検査）。"""
    found = _apply(tmp_path, monkeypatch)
    marks = {
        mark: sorted(name for name, data in found.items() if mark.encode() in data)
        for mark in SUBSTITUTED
    }
    assert marks == {
        "<consumption-commit>": sorted(
            [PERMIT_FILE, FINAL_EVALUATION_FILE, REPORT_FILE, LEDGER_GOLDEN]
        ),
        "<final-evaluation-sha256>": [LEDGER_GOLDEN],
    }
