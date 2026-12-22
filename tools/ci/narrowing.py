"""変更の範囲でテストを絞る規則（D52 第4.1節・第4.2節）。

変更のパスの一覧と PR の枝の名前から、全部の実行か絞った実行かを決める。絞った実行では、構造の
テストと、入力の申告が変更のパスに当たるテストファイルだけを走らせる。迷ったら全部の実行にする。

main への push とラベル `ci-full` の付いた PR は、`ci.yml` が pytest に引数を渡さないので、ここには
来ない（全部の実行になる）。
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from tools.ci.repo_inputs import covers

#: `research/` だけを変える定型 PR も絞るか。実行器の止まり `MAIN_CI_FAILED`（D52 の実装 PR 4）が
#: main に入った後に、実装 PR 3b で True にする（D52 の仮置き 19）。切り替えはこの 1 か所。
NARROW_ROUTINE_RESEARCH = False

#: 絞った実行でも必ず走らせるテストの置き場（構造のテスト）。
ALWAYS_RUN = "tests/architecture/"

#: 実行器が作る定型 PR の枝の名前の始まり（D52 の仮置き 21）。
_ROUTINE_BRANCH = "runner/"


@dataclass(frozen=True)
class Decision:
    """絞るかどうかと、その理由（D52 第4.1節の表のどの行か）。"""

    narrow: bool
    reason: str


def decide(changed: Sequence[str] | None, branch: str) -> Decision:
    """PR の実行を絞るかを決める。`changed` の None は、変更の一覧が取れなかったこと。

    上の行から順に当てる（D52 第4.1節の表と同じ並び）。
    """
    if not changed:
        return Decision(False, "変更の一覧が空か、取れない")
    if not branch:
        return Decision(False, "PR の枝の名前が取れない")
    if all(path.startswith("docs/") for path in changed):
        return Decision(True, "すべてのパスが docs/ の下")
    in_research = [path.startswith("research/") for path in changed]
    if branch.startswith(_ROUTINE_BRANCH):
        if not all(in_research):
            return Decision(False, "定型 PR が research/ の外のパスを含む")
        if NARROW_ROUTINE_RESEARCH:
            return Decision(True, "定型 PR で、すべてのパスが research/ の下")
        return Decision(False, "research/ だけの定型 PR（D52 の実装 PR 3b まで絞らない）")
    if any(in_research):
        return Decision(False, "定型 PR ではない PR が research/ の下のパスを含む")
    return Decision(False, "docs/ と research/ の外のパスを含む")


def is_selected(test_file: str, declared: Iterable[str], changed: Sequence[str]) -> bool:
    """絞った実行で、このテストファイルを走らせるか（D52 第4.2節）。"""
    return test_file.startswith(ALWAYS_RUN) or any(
        covers(entry, path) for entry in declared for path in changed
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
