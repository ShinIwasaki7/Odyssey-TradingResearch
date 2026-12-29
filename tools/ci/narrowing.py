"""変更の範囲でテストを絞る規則（D52 第4.1節・第4.2節・第4.10節）。

変更のパスの一覧と PR のブランチの名前から、全部の実行か絞った実行かを決める。絞った実行では、構造の
テストと、入力の申告が変更のパスに当たるテストファイルだけを実行する。ツール（`tools/`）だけの PR
では、変えたファイルに届くテストファイルも実行する（`tools/ci/reach.py`）。迷ったら全部の
実行にする。

main への push とラベル `ci-full` の付いた PR では、`ci.yml` がこの規則を当てない（必ず全部の実行に
なる）。
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from tools.ci.reach import ReachGraph, is_test_file
from tools.ci.repo_inputs import covers

#: `research/` だけを変える定型 PR も絞るか（D52 の決定 2）。Voyager Research Engine の止まり
#: `MAIN_CI_FAILED`（実装 PR 4）が main に入ったので、実装 PR 3b で True にした（仮置き 19）。
#: 切り替えはこの 1 か所。
NARROW_ROUTINE_RESEARCH = True

#: ツールだけの PR も絞るか（D52 の決定 17、仮置き 34）。偽にすれば全部の実行に戻る。切り替えはこの
#: 1 か所。
NARROW_TOOLS_ONLY = True

#: 絞った実行でも必ず実行するテストの保存先（構造のテスト）。
ALWAYS_RUN = "tests/architecture/"

#: Voyager Research Engine が作る定型 PR のブランチの名前の始まり（D52 の仮置き 21）。
_ROUTINE_BRANCH = "runner/"


@dataclass(frozen=True)
class Decision:
    """絞るかどうかと、その理由（D52 第4.1節の表のどの行か）。

    `unrelated` は、ツールだけの PR で、変えたどのファイルにも届かないと分かったテストファイル。
    ほかの PR では None（届くかどうかを見ない）。
    """

    narrow: bool
    reason: str
    unrelated: frozenset[str] | None = None


def plan(root: Path, changed: Sequence[str] | None, branch: str) -> Decision:
    """PR の実行を絞るかを決め、ツールだけの PR なら、外してよいテストファイルまで求める。

    求められないとき（構文を読めないファイル、読み出しの失敗、途中の例外）は全部の実行にする
    （D52 第4.10.3節）。
    """
    decision = decide(changed, branch)
    if not changed or decision.unrelated is None:
        return decision
    try:
        return _with_reach(root, changed, decision)
    except Exception as error:  # noqa: BLE001 - 何が起きても、絞らない向きに倒す
        return Decision(False, f"届くテストを求められない: {type(error).__name__}: {error}")


def _with_reach(root: Path, changed: Sequence[str], decision: Decision) -> Decision:
    """ツールだけの PR の、リポジトリの中身を読んで決まる分（D52 第4.10.1節・第4.10.3節）。"""
    graph = ReachGraph(root, changed)
    used = sorted(graph.runner_tools().intersection(changed))
    if used:
        reason = "Voyager Research Engine の本体が import するツールを変えた"
        return Decision(False, f"{reason}: {used[0]}")
    related: set[str] = set()
    for path in changed:
        # 文書を読むテストは申告で選ぶ。消したテストファイルには、届くテストが無くてよい。
        if path.startswith("docs/") or (is_test_file(path) and path not in graph.tests):
            continue
        reaching = graph.tests_reaching(path)
        if not reaching:
            return Decision(False, f"どのテストも届かないファイルを変えた: {path}")
        related |= reaching
    return Decision(True, decision.reason, graph.tests - related)


def decide(changed: Sequence[str] | None, branch: str) -> Decision:
    """変えたパスとブランチの名前だけで決まる行。`changed` の None は、変更の一覧が
    取れなかったこと。

    上の行から順に当てる（D52 第4.1節の表と同じ並び）。ツールだけの PR の行は、ここではパスの条件
    だけを見る。外してよいテストファイルはまだ分からないので空にして返し、`plan` が求める。
    """
    if not changed:
        return Decision(False, "変更の一覧が空か、取れない")
    if not branch:
        return Decision(False, "PR のブランチの名前が取れない")
    if all(path.startswith("docs/") for path in changed):
        return Decision(True, "すべてのパスが docs/ の下")
    in_research = [path.startswith("research/") for path in changed]
    if branch.startswith(_ROUTINE_BRANCH):
        if not all(in_research):
            return Decision(False, "定型 PR が research/ の外のパスを含む")
        if NARROW_ROUTINE_RESEARCH:
            return Decision(True, "定型 PR で、すべてのパスが research/ の下")
        return Decision(False, "research/ だけの定型 PR（絞る切り替えが切れている）")
    if any(in_research):
        return Decision(False, "定型 PR ではない PR が research/ の下のパスを含む")
    problem = _not_tools_only(changed)
    if problem is not None:
        return Decision(False, problem)
    if not NARROW_TOOLS_ONLY:
        return Decision(False, "道具だけの PR（絞る切り替えが切れている）")
    return Decision(True, "道具だけの PR", frozenset())


def _not_tools_only(changed: Sequence[str]) -> str | None:
    """パスだけで分かる、ツールだけの PR ではない理由（D52 第4.10.1節の表）。当たれば None。"""
    for path in changed:
        if path.startswith("docs/"):
            continue
        if not path.startswith(("tools/", "tests/")):
            return f"docs/・tools/・tests/ の外のパスを含む: {path}"
        if path.startswith("tools/ops/"):
            return f"Voyager Research Engine のツール（tools/ops/）を変えた: {path}"
        if path.startswith("tools/ci/"):
            return f"絞る仕組み（tools/ci/）を変えた: {path}"
        if not path.endswith(".py"):
            return f"tools/ か tests/ の Python でないファイルを変えた: {path}"
        if path.rsplit("/", 1)[-1] == "conftest.py":
            return f"conftest.py を変えた: {path}"
    if not any(path.startswith("tools/") for path in changed):
        return "tools/ のパスが無く、tests/ を変えた"
    return None


def describe(decision: Decision, changed: int) -> str:
    """ログに出す範囲の 1 行。司令塔が読む（docs/pr_review_policy.md §7）。`changed` はパスの数。"""
    if not decision.narrow:
        return f"テストの範囲: 全部の実行（理由: {decision.reason}）"
    return f"テストの範囲: 絞った実行（理由: {decision.reason}。変更のパス {changed} 件）"


def is_selected(
    test_file: str,
    declared: Iterable[str],
    changed: Sequence[str],
    unrelated: frozenset[str] | None = None,
) -> bool:
    """絞った実行で、このテストファイルを実行するか（D52 第4.2節・第4.10.2節）。

    ツールだけの PR で外すのは、届かないと分かったテストファイルだけ（知らないファイルは実行する）。
    """
    return (
        test_file.startswith(ALWAYS_RUN)
        or (unrelated is not None and test_file not in unrelated)
        or any(covers(entry, path) for entry in declared for path in changed)
    )


def changed_paths(root: Path, base: str) -> tuple[str, ...] | None:
    """`base` と HEAD の差分のパス。取れなければ None。

    名前を変えたファイルは「消した」と「足した」に分けて、前と後の両方のパスを返す。
    """
    try:
        completed = subprocess.run(
            ["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--"],
            cwd=root,
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return tuple(os.fsdecode(path) for path in completed.stdout.split(b"\0") if path)
