"""計測だけの道具（main に入れない）: ファイルごとの時間と、働き手ごとの終わりの時刻を出す。"""

import time
from collections import defaultdict

import pytest

_BEGAN = time.time()
_seconds: dict[str, float] = defaultdict(float)
_tests: dict[str, set[str]] = defaultdict(set)
_spans: dict[tuple[str, str], list[float]] = {}


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    node = getattr(report, "node", None)
    if node is None:  # 働き手の側では数えない
        return
    file = report.nodeid.split("::", 1)[0]
    _seconds[file] += report.duration
    _tests[file].add(report.nodeid)
    span = _spans.setdefault((node.gateway.id, file), [report.start, report.stop])
    span[0], span[1] = min(span[0], report.start), max(span[1], report.stop)


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if not _spans:
        return
    line = terminalreporter.write_line
    line(f"FIRSTTEST\t{min(span[0] for span in _spans.values()) - _BEGAN:.1f}")
    for worker in sorted({worker for worker, _ in _spans}):
        mine = sorted((span, file) for (name, file), span in _spans.items() if name == worker)
        busy = sum(stop - start for (start, stop), _ in mine)
        line(f"WORKER\t{worker}\t終わり {mine[-1][0][1] - _BEGAN:.1f}\t働いた秒 {busy:.1f}")
        for (start, stop), file in mine[-3:]:
            line(f"WORKERLAST\t{worker}\t{start - _BEGAN:.1f}\t{stop - _BEGAN:.1f}\t{file}")
    for file in sorted(_seconds, key=lambda file: -_seconds[file]):
        line(f"FILETIME\t{file}\t{_seconds[file]:.3f}\t{len(_tests[file])}")
