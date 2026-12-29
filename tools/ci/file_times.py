"""テストファイルごとの秒を、ログに出す pytest の部品（D52 第3.5.4節）。

引数 `--file-times` があるときだけ、リポジトリの直下の conftest.py が主のプロセスに足す。時間の表
（`tools/ci/test_times.tsv`）を作り直すツール（`tools/ci/shards.py`）が、この行を読む。
"""

from __future__ import annotations

from collections import defaultdict

import pytest

#: 1 行の始まりの印。続けて、テストファイルのパスと秒を、タブで区切って書く。
MARK = "FILETIME"

#: 全部の行を出し終えた印。続けて pytest の終了コードを書く。途中で終わった台を見分けるため。
END_MARK = "FILETIME_END"


class FileTimes:
    """報告（準備・本体・片付け）の秒を、ファイルごとに足す。並列の実行の働き手には足さない。"""

    def __init__(self) -> None:
        self._seconds: dict[str, float] = defaultdict(float)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self._seconds[report.nodeid.split("::", 1)[0]] += report.duration

    def pytest_terminal_summary(
        self, terminalreporter: pytest.TerminalReporter, exitstatus: int
    ) -> None:
        for file, seconds in sorted(self._seconds.items(), key=lambda item: (-item[1], item[0])):
            terminalreporter.write_line(f"{MARK}\t{file}\t{seconds:.3f}")
        terminalreporter.write_line(f"{END_MARK}\t{int(exitstatus)}")
