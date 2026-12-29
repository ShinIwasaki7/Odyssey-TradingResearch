"""テストの入力の守りのフック（D52 第4.4節）と、変更の範囲でテストを選ぶ仕組み（同 第4.5節）。

守りのフック（D52 の決定 4・6）:
テストが本物のリポジトリの `docs/`・`research/` の下を開く・一覧すると、そのパスがテスト
ファイルの申告（`pytestmark = pytest.mark.repo_inputs(...)`）に当たるかを確かめ、当たらなければ
そのテストを落とす。テストの収集のとき（import のとき）の読みは、どのファイルの申告とも照合
できないので、収集の失敗にして実行全体を失敗にする（D52 の仮置き 9）。

`tests/conftest.py` ではなくリポジトリの直下に置くのは、`.claude/skills` の下のテストにも
効かせるためである（D52 の仮置き 22）。手元でも CI でも常に働く。

選ぶ仕組み（D52 の決定 3・17、仮置き 10）: 引数
`--narrow-to-changes=<基点のコミット>:<PR のブランチの名前>` があるときだけ、変更のパスから
`tools/ci/narrowing.py` の規則で全部の実行か絞った実行かを決め、
絞った実行では当たらないテストを外す。引数が無ければ何も外さない。
並列の実行では、主のプロセスが 1 回だけ決めて、働き手に渡す（D52 第4.10.3節）。
"""

from __future__ import annotations

import time
from collections.abc import Generator, Iterable, Sequence
from pathlib import Path

import pytest

from tools.ci.file_times import FileTimes
from tools.ci.narrowing import Decision, changed_paths, describe, is_selected, plan
from tools.ci.repo_inputs import MARKER, ReadRecorder, undeclared

_ROOT = Path(__file__).parent
_RECORDER = ReadRecorder(str(_ROOT))
_RECORDER.install()

_NARROW_OPTION = "--narrow-to-changes"
_TIMES_OPTION = "--file-times"
_DECISION = pytest.StashKey[Decision]()
_CHANGED = pytest.StashKey[tuple[str, ...]]()
_SECONDS = pytest.StashKey[float]()
_FILES_SHOWN = pytest.StashKey[bool]()


def _declared(item: pytest.Item) -> tuple[str, ...]:
    """テストファイルの申告（モジュールの `pytestmark` に書いたものだけ）。"""
    module = item.getparent(pytest.Module)
    if module is None:
        return ()
    return tuple(
        str(path) for mark in module.own_markers if mark.name == MARKER for path in mark.args
    )


def _fail(report: pytest.TestReport | pytest.CollectReport, message: str) -> None:
    """報告を失敗にする。もとから失敗なら、もとの理由を残して節を足す。"""
    if report.failed:
        report.sections.append(("repo_inputs", message))
        return
    report.outcome = "failed"
    report.longrepr = message
    # 期待された失敗（xfail）の印が残ると、pytest は失敗に数えず、終了コードが 0 になる。
    if hasattr(report, "wasxfail"):
        del report.wasxfail


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    report = yield
    paths = _RECORDER.drain()
    if paths:
        _fail(
            report,
            f"{collector.nodeid or 'テストの収集'}: 収集のとき（import のとき）に、"
            f"本物のリポジトリの次のパスを読んだ: {', '.join(paths)}。"
            "読みをテストかフィクスチャの中へ移し、"
            "ファイルの先頭の pytestmark に申告する（D52 第4.4節）。",
        )
    return report


def pytest_collection_finish() -> None:
    # 収集の報告の後（ほかのフックの中など）に読んだ分。最初のテストの読みに混ぜない。
    paths = _RECORDER.drain()
    if paths:
        raise pytest.UsageError(
            f"テストの収集のときに、本物のリポジトリの次のパスを読んだ: {', '.join(paths)}"
            "（D52 第4.4節）"
        )


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(
    item: pytest.Item,
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    # 準備・本体・片付けのそれぞれの後に呼ばれるので、読みはその段の報告に付く。
    report = yield
    missing = undeclared(_RECORDER.drain(), _declared(item))
    if missing:
        file = _file_of(item.nodeid)
        arguments = ", ".join(f'"{path}"' for path in missing)
        _fail(
            report,
            f"{file} が、申告の無い本物のリポジトリのパスを読んだ: {', '.join(missing)}。"
            f"ファイルの先頭の申告に足す: pytestmark = pytest.mark.{MARKER}({arguments})"
            "（D52 第4.3節・第4.4節）。",
        )
    return report


# --- 変更の範囲でテストを選ぶ（D52 第4.5節） ---------------------------------------------------


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        _NARROW_OPTION,
        metavar="BASE:BRANCH",
        help="BASE と HEAD の差分と PR の枝の名前から、走らせるテストを選ぶ（D52 第4.1節）",
    )
    parser.addoption(
        _TIMES_OPTION,
        action="store_true",
        help="テストファイルごとの秒を、終わりに出す（D52 第3.5.4節）",
    )


#: 主のプロセスが決めたことを、並列の実行の働き手に渡すときの名前。
_HANDED = "odyssey_narrowing"


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption(_TIMES_OPTION) and not hasattr(config, "workerinput"):
        config.pluginmanager.register(FileTimes())
    handed = getattr(config, "workerinput", {}).get(_HANDED)
    if handed is not None:
        narrow, reason, unrelated, paths = handed
        known = None if unrelated is None else frozenset(unrelated)
        config.stash[_DECISION] = Decision(narrow, reason, known)
        config.stash[_CHANGED] = tuple(str(path) for path in paths)
        return
    value = config.getoption(_NARROW_OPTION)
    if value is None:
        config.stash[_DECISION] = Decision(False, f"引数 {_NARROW_OPTION} が無い")
        config.stash[_CHANGED] = ()
        return
    # git の参照の名前に `:` は使えないので、最初の `:` で必ず分けられる。
    base, _, branch = str(value).partition(":")
    changed = changed_paths(_ROOT, base)
    started = time.monotonic()
    config.stash[_DECISION] = plan(_ROOT, changed, branch)
    config.stash[_SECONDS] = time.monotonic() - started
    config.stash[_CHANGED] = changed or ()


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: object) -> None:
    config = getattr(node, "config", None)
    workerinput = getattr(node, "workerinput", None)
    if not isinstance(config, pytest.Config) or not isinstance(workerinput, dict):
        return
    decision, changed = config.stash[_DECISION], config.stash[_CHANGED]
    unrelated = None if decision.unrelated is None else sorted(decision.unrelated)
    workerinput[_HANDED] = (decision.narrow, decision.reason, unrelated, list(changed))


def pytest_report_header(config: pytest.Config) -> str | list[str]:
    decision = config.stash[_DECISION]
    line = describe(decision, len(config.stash[_CHANGED]))
    if not decision.narrow:
        return line
    seconds = config.stash.get(_SECONDS, None)
    # 並列の実行の働き手は求めていないので、時間を持たない。
    if decision.unrelated is None or seconds is None:
        return line
    return [line, f"届くテストを求めた時間: {seconds:.1f} 秒"]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not config.stash[_DECISION].narrow:
        return
    changed = config.stash[_CHANGED]
    unrelated = config.stash[_DECISION].unrelated
    kept: list[pytest.Item] = []
    dropped: list[pytest.Item] = []
    for item in items:
        selected = is_selected(_file_of(item.nodeid), _declared(item), changed, unrelated)
        (kept if selected else dropped).append(item)
    if dropped:
        items[:] = kept
        config.hook.pytest_deselected(items=dropped)


def pytest_report_collectionfinish(config: pytest.Config, items: Sequence[pytest.Item]) -> str:
    return _selected_files(config, (item.nodeid for item in items))


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(node: object, ids: Sequence[str]) -> None:
    # 並列の実行では、集めるのは働き手だけで、上のフックは呼ばれない。どの働き手も同じテストを
    # 集めるので、最初に終わった 1 つの分だけを出す。
    config = getattr(node, "config", None)
    if not isinstance(config, pytest.Config) or config.stash.get(_FILES_SHOWN, False):
        return
    config.stash[_FILES_SHOWN] = True
    text = _selected_files(config, ids)
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if text and reporter is not None:
        reporter.write_line(f"\n{text}")


def _file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def _selected_files(config: pytest.Config, nodeids: Iterable[str]) -> str:
    """絞った実行で選ばれたテストファイルの一覧。全部の実行では空。"""
    if not config.stash[_DECISION].narrow:
        return ""
    files = sorted({_file_of(nodeid) for nodeid in nodeids})
    return "\n".join([f"選ばれたテストファイル: {len(files)} 件", *(f"  {file}" for file in files)])
