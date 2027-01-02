"""Voyager Research Engine の止まり理由の文字列がすべて理由の表にあること（D35 §4.3 の PR 1-3 の 3。
付録 A の OPS-7）。

Voyager Research Engine（`tools/ops/research_runner/`）は止まり理由を文字列の識別子で
書き（`_stop_card(ctx, card,
"CI_FAILED")` など）、理由の表 `REASONS` を引く。綴りを誤ると、無人の実行の途中で初めて `KeyError`
になる。そこで、Voyager Research Engine の全モジュールのソースを実行せずに読み（`ast`）、
大文字と `_` だけの 5 文字
以上の文字列の定数（`"[A-Z_]{5,}"` の形）を集め、**理由の表に無いものが、下に名前で挙げた「止まり
理由でない文字列」とちょうど一致する**ことを確かめる。新しい文字列を足したら、理由の表に足すか、
下の一覧に足すかを意識して選ぶことになる。

数えないもの: 公開の名前の一覧 `__all__` の要素（値ではなく名前）。説明文とコメントは定数ではない
ので数えない。
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path

from tools.ops.research_runner.reasons import REASONS

RUNNER_DIR = Path(__file__).resolve().parents[3] / "tools" / "ops" / "research_runner"

_UPPER = re.compile(r"[A-Z_]{5,}")

#: 止まり理由でない大文字の文字列（着手時の main c93dbb6 で数えた 53 個。値の意味ごとに並べた）。
NON_REASON_LITERALS = frozenset(
    {
        # AWS をやめて無くなった理由（古い状態から外すための一覧 `RETIRED_REASONS`。D71 §7.13）。
        "CLOUD_BUDGET",
        # 審査・候補の結果（試行台帳・審査台帳の値と、カードの `review`）。
        "PROCEED",
        "DO_NOT_PROCEED",
        "DEFERRED",
        "ADVANCE",
        "NOT_ADVANCE",
        "NOT_CANDIDATE",
        "MEETS_STANDARD",
        "MET_IN_MECHANISM_CHECK",
        # 再現の結果（カードの `repro`）。
        "MATCH",
        "MISMATCH",
        # 再現の報告の判定（`reproduction.json` の `verdict`。D07 §21.2）。
        "ENVIRONMENT_MISMATCH",
        "RESULT_MISMATCH",
        "MANIFEST_TAMPERED",
        "RUN_ID_MISMATCH",
        # カードの終わり方・台帳の行の値。
        "REPORTED",
        "HUMAN_DECLINED",
        "HUMAN_ENDED",
        "FINAL_VALIDATED",
        "FINAL_STATE_A",
        "FINISHED",
        "STARTED",
        "CONSUMED",
        "FINAL_EVALUATION",
        # 比較の基準の試みの終わり方（D45 実装 A-2。止めて問わない。基準の記録の失敗の理由）。
        "BASELINE_DONE",
        "BASELINE_PREREG_REJECTED",
        # 段の比較の表に書く「出せない」の理由（D45 §22。止めて問わない）。
        "PROGRAM_DIFFERS",
        "PROGRAM_UNAVAILABLE",
        "LAUNCH_HALTED",
        "TURNED_OFF",
        "TOOL_FAILED",
        "STOPPED_MIDWAY",
        "RESULT_NOT_RECORDED",
        # バックテストの記録の状態と、失敗の原因の種類（D25 §4.6 の `CONVERSION_STALE` の検査）。
        "FAILED_DATA_ERROR",
        "OTHER",
        "CONVERSION_STALENESS_EXCEEDED",
        "CONVERSION_SKEW_EXCEEDED",
        "CONVERSION_NO_ROUTE",
        "CONVERSION_NO_OBSERVATION",
        # エージェントの出力の値（分析役の判断・確かめ役の理由の識別子・境目の破れ）。
        "AMBIGUOUS",
        "CHANGE",
        "FINISH",
        "REASON_NOT_FROM_MEMO",
        "CONTENT_NOT_MATCHING_REASON",
        "PREDICTION_OR_RESULT_PLACE_MISSING",
        "DIGITS_IN_REPORT_TEXT",
        "BOUNDARY_BROKEN",
        # GitHub の PR・検査の状態と結論。
        "MERGED",
        "CLOSED",
        "PENDING",
        "READY",
        "MISSING",
        "FAILED",
        "STALE_FAILURE",
        "RUNNING",
        "REJECTED",
        "SUCCESS",
        "NEUTRAL",
        "SKIPPED",
        "CANCELLED",
        "COMPLETED",
        "EXPECTED",
        # GitHub の書き手の印（リポジトリの持ち主）。
        "OWNER",
        # 環境変数の名前。
        "CLAUDECODE",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS",
        "GIT_INDEX_FILE",
        # 実機の検証の印。
        "AGENT",
        "CANARY",
        "INSIDE",
        "SECRET",
        # ディスクの片付けの残した理由。
        "LINK_OR_SPECIAL_FILE",
        "RUN_IDS_UNREADABLE",
        "NO_SEARCH_RECORD",
        "REPRO_NOT_MATCHED",
        # 定数の名前の文字列。
        "VARIANT_MODES",
        # 図の作成の記録の結果の識別子（D41 の仮置き 27。止まり理由ではない。図の作成の失敗は
        # 止まる理由にしない（仮置き 26））。
        "FIGURE_DONE",
        "FIGURE_CHECK_FAILED",
        "FIGURE_QUESTION",
        "FIGURE_WORKER_FAILED",
        "FIGURE_WORKER_LOST",
        "FIGURE_BOUNDARY_BROKEN",
        "FIGURE_LAUNCH_FAILED",
        # 事前スクリーニングの成果物の状態（D46 実装 PR 2 の `screening.json` の `status`。
        # 止まり理由ではない。事前スクリーニングの失敗は止まる理由にしない（決定 D46-P14））。
        "AVAILABLE",
        "UNAVAILABLE",
        # 試行台帳の行の種類の欄の値「前さばき」（D46 第6.3節。止まり理由ではない。
        # `ledger_rows` が、まだ git に無い事前スクリーニングの行を見分けるためだけに読む）。
        "SCREENING",
        # 同じ欄の値「段」（D45 第21.5節。止まり理由ではない。まだ git に無い段の行を
        # 見分けるために読む）。
        "STAGE",
        # 発想役のカードを捨てた理由（D47 §9 の週の要約の行、D47 実装 PR 3。止まり理由ではない。
        # 種類の札では捨てない（決定 D47-5））。
        "CHECK_FAILED",
        "OVER_CAPACITY",
        # 兄弟の決まりに外れて捨てた理由（D47 §11.5 の PR4-10、D47 実装 PR 4。止まり理由ではない）。
        "SIBLING_RULE",
    }
)


def _all_elements(tree: ast.Module) -> set[int]:
    """`__all__` の代入の右辺に含まれる節の識別（数えない）。"""
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets: list[ast.expr] = list(node.targets)
            value: ast.expr | None = node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if value is not None and any(
            isinstance(target, ast.Name) and target.id == "__all__" for target in targets
        ):
            skipped.update(id(item) for item in ast.walk(value))
    return skipped


def upper_case_literals() -> dict[str, list[str]]:
    """Voyager Research Engine の全モジュールの大文字の文字列の定数 →
    現れた場所（`ファイル:行`）。"""
    found: dict[str, list[str]] = defaultdict(list)
    for path in sorted(RUNNER_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        skipped = _all_elements(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _UPPER.fullmatch(node.value)
                and id(node) not in skipped
            ):
                found[node.value].append(f"{path.name}:{node.lineno}")
    return dict(found)


def test_every_upper_case_literal_of_the_runner_is_a_reason_or_a_listed_non_reason() -> None:
    found = upper_case_literals()
    unknown = {
        name: places
        for name, places in found.items()
        if name not in REASONS and name not in NON_REASON_LITERALS
    }
    assert unknown == {}, (
        "理由の表 REASONS に無い大文字の文字列がある。止まり理由なら綴りを確かめて表に足し、"
        "止まり理由でないなら NON_REASON_LITERALS に足す"
    )
    # 一覧が古くなっていない（消えた文字列を一覧に残さない）。
    assert set(found) - set(REASONS) == NON_REASON_LITERALS


def test_the_non_reason_list_does_not_hide_a_reason() -> None:
    assert NON_REASON_LITERALS.isdisjoint(REASONS)


def test_worker_failed_is_used_by_the_runner_and_is_in_the_table() -> None:
    """名前で参照するテストが無かった `WORKER_FAILED`（OPS-7）も、本体が書き、表にある。"""
    places = upper_case_literals()["WORKER_FAILED"]
    assert any(not place.startswith("reasons.py:") for place in places), places
    assert "WORKER_FAILED" in REASONS
