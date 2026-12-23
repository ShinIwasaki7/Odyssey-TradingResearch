"""計測だけの道具（main に入れない）: 範囲を決める係の代わり。"""

import os
from pathlib import Path

from tools.ci.narrowing import changed_paths, plan

root = Path.cwd()
decision = plan(root, changed_paths(root, "HEAD^1"), os.environ["PR_BRANCH"])
print(f"テストの範囲: {'絞った実行' if decision.narrow else '全部の実行'}（{decision.reason}）")
