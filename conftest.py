"""テストの入力の守りのフック（D52 第4.4節、D52 の決定 4・6）。

テストが本物のリポジトリの `docs/`・`research/` の下を開く・一覧すると、そのパスがテスト
ファイルの申告（`pytestmark = pytest.mark.repo_inputs(...)`）に当たるかを確かめ、当たらなければ
そのテストを落とす。テストの収集のとき（import のとき）の読みは、どのファイルの申告とも照合
できないので、収集の失敗にして実行全体を失敗にする（D52 の仮置き 9）。

`tests/conftest.py` ではなくリポジトリの直下に置くのは、`.claude/skills` の下のテストにも
効かせるためである（D52 の仮置き 22）。手元でも CI でも常に働く。
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest

from tools.ci.repo_inputs import MARKER, ReadRecorder, undeclared

_RECORDER = ReadRecorder(str(Path(__file__).parent))
_RECORDER.install()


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
        file = item.nodeid.split("::", 1)[0]
        arguments = ", ".join(f'"{path}"' for path in missing)
        _fail(
            report,
            f"{file} が、申告の無い本物のリポジトリのパスを読んだ: {', '.join(missing)}。"
            f"ファイルの先頭の申告に足す: pytestmark = pytest.mark.{MARKER}({arguments})"
            "（D52 第4.3節・第4.4節）。",
        )
    return report
